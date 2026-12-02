import { mkdirSync, readFileSync, renameSync, writeFileSync, existsSync } from 'node:fs'
import { join } from 'node:path'
import { buildCohort, type CountedFollower } from '../lib/cohort.ts'
import { computeUser } from '../lib/compute.ts'
import { FOLLOWER_PAGE, FOLLOWER_PAGE_FALLBACK, HOST_ID, TWEET_CAP, TWEET_PAGE, YEAR } from '../lib/constants.ts'
import { todayPacific } from '../lib/dates.ts'
import type { Profile, RawPost } from '../lib/types.ts'
import { followersUrl, mapTweet, mapUser, resolveKnownHandles, tweetsUrl, userUrl, type ApiIncludes, type ApiTweet, type ApiUser } from '../lib/xapi.ts'
import { writeWrapped } from '../lib/write.ts'

type CountState = {
  handle: string
  done: boolean
  complete: boolean
  skipped: string | null
  nextToken: string | null
  posts: RawPost[]
  requests: number
}

type Checkpoint = {
  version: 1
  hostId: string
  year: number
  through: string
  updatedAt: string
  host: Profile | null
  followerList: { done: boolean; nextToken: string | null; users: Profile[] }
  counts: Record<string, CountState>
  stats: { userRequests: number; followerRequests: number; tweetRequests: number }
}

function arg(name: string, fallback: string): string {
  const eq = process.argv.find((a) => a.startsWith(`${name}=`))
  if (eq) return eq.slice(name.length + 1)
  const i = process.argv.indexOf(name)
  if (i !== -1 && process.argv[i + 1] && !process.argv[i + 1].startsWith('--')) return process.argv[i + 1]
  return fallback
}

function throughDate(year: number): string {
  const today = todayPacific()
  const end = `${year}-12-31`
  const start = `${year}-01-01`
  if (today < start) return start
  if (today > end) return end
  return today
}

function scrub(text: string, token: string): string {
  return token ? text.split(token).join('***') : text
}

function sleep(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

type Got = { status: number; body: unknown; text: string }

async function xget(url: string, token: string): Promise<Got> {
  for (let attempt = 0; attempt < 8; attempt++) {
    const res = await fetch(url, { headers: { Authorization: `Bearer ${token}` } })
    const text = await res.text()
    let body: unknown = null
    try {
      body = text ? JSON.parse(text) : null
    } catch {
      body = { title: text.slice(0, 240) }
    }
    if (res.status === 401) {
      throw new Error('X rejected the bearer token (HTTP 401). Check X_BEARER_TOKEN.')
    }
    if (res.status === 429 || res.status >= 500) {
      const reset = Number(res.headers.get('x-rate-limit-reset'))
      const wait = res.status === 429 && Number.isFinite(reset) ? Math.max(1000, reset * 1000 - Date.now() + 750) : Math.min(60_000, 1000 * 2 ** attempt)
      console.error(`HTTP ${res.status}. Waiting ${Math.ceil(wait / 1000)}s before retry ${attempt + 1}.`)
      await sleep(wait)
      continue
    }
    const remaining = Number(res.headers.get('x-rate-limit-remaining'))
    const reset = Number(res.headers.get('x-rate-limit-reset'))
    if (res.ok && remaining === 0 && Number.isFinite(reset)) {
      const wait = Math.max(1000, reset * 1000 - Date.now() + 750)
      console.error(`Rate window empty. Waiting ${Math.ceil(wait / 1000)}s.`)
      await sleep(wait)
    }
    if (!res.ok) {
      const message = scrub(text.slice(0, 400), token)
      const error = new Error(`HTTP ${res.status} from X: ${message}`) as Error & { status: number; bodyText: string }
      error.status = res.status
      error.bodyText = text
      throw error
    }
    return { status: res.status, body, text }
  }
  throw new Error('Gave up after repeated rate limits or server errors.')
}

function save(path: string, cp: Checkpoint) {
  cp.updatedAt = new Date().toISOString()
  const tmp = `${path}.tmp`
  writeFileSync(tmp, JSON.stringify(cp))
  renameSync(tmp, path)
}

function emptyCheckpoint(hostId: string, year: number, through: string): Checkpoint {
  return {
    version: 1,
    hostId,
    year,
    through,
    updatedAt: new Date().toISOString(),
    host: null,
    followerList: { done: false, nextToken: null, users: [] },
    counts: {},
    stats: { userRequests: 0, followerRequests: 0, tweetRequests: 0 },
  }
}

function load(path: string, hostId: string, year: number, through: string): Checkpoint {
  if (!existsSync(path)) return emptyCheckpoint(hostId, year, through)
  const cp = JSON.parse(readFileSync(path, 'utf8')) as Checkpoint
  if (cp.version !== 1) throw new Error(`Unknown checkpoint version at ${path}`)
  if (cp.hostId !== hostId || cp.year !== year) {
    throw new Error(`Checkpoint is for ${cp.hostId} in ${cp.year}. Delete ${path} to start over, or pass the matching --host and --year.`)
  }
  cp.through = through
  return cp
}

async function fetchHost(cp: Checkpoint, token: string) {
  if (cp.host) return
  const got = await xget(userUrl(cp.hostId), token)
  cp.stats.userRequests++
  const data = (got.body as { data?: ApiUser }).data
  if (!data?.id) throw new Error('User lookup returned no account.')
  cp.host = mapUser(data)
  console.log(`Host @${cp.host.handle} (${cp.host.followers.toLocaleString('en-US')} followers on the profile).`)
}

async function fetchFollowers(cp: Checkpoint, token: string, path: string) {
  let pageSize = FOLLOWER_PAGE
  while (!cp.followerList.done) {
    const url = followersUrl(cp.hostId, pageSize, cp.followerList.nextToken)
    let got: Got
    try {
      got = await xget(url, token)
    } catch (error) {
      const status = (error as { status?: number; bodyText?: string }).status
      const bodyText = (error as { bodyText?: string }).bodyText ?? ''
      if (status === 400 && pageSize > FOLLOWER_PAGE_FALLBACK && /max_results/i.test(bodyText)) {
        pageSize = FOLLOWER_PAGE_FALLBACK
        console.error(`Follower page size ${FOLLOWER_PAGE} was rejected. Retrying at ${pageSize}.`)
        continue
      }
      throw error
    }
    cp.stats.followerRequests++
    const payload = got.body as { data?: ApiUser[]; meta?: { next_token?: string } }
    const batch = payload.data ?? []
    const seen = new Set(cp.followerList.users.map((u) => u.id))
    for (const user of batch) {
      if (!user?.id || seen.has(user.id)) continue
      const profile = mapUser(user)
      cp.followerList.users.push(profile)
      seen.add(user.id)
      if (profile.protected && !cp.counts[profile.id]) {
        cp.counts[profile.id] = {
          handle: profile.handle,
          done: true,
          complete: true,
          skipped: 'protected',
          nextToken: null,
          posts: [],
          requests: 0,
        }
      }
    }
    cp.followerList.nextToken = payload.meta?.next_token ?? null
    cp.followerList.done = !cp.followerList.nextToken
    save(path, cp)
    console.log(`Follower list: ${cp.followerList.users.length}${cp.followerList.done ? ' (complete)' : ''}.`)
  }
}

async function fetchTimeline(cp: Checkpoint, token: string, profile: Profile, path: string) {
  const state = cp.counts[profile.id] ?? {
    handle: profile.handle,
    done: false,
    complete: true,
    skipped: null,
    nextToken: null,
    posts: [],
    requests: 0,
  }
  cp.counts[profile.id] = state
  const ids = new Map<string, string>([[cp.hostId, cp.host?.handle ?? ''], [profile.id, profile.handle]])
  const start = `${cp.year - 1}-12-31T00:00:00Z`
  const end = `${cp.year + 1}-01-01T08:00:00Z`
  while (!state.done) {
    if (state.posts.length >= TWEET_CAP) {
      state.done = true
      state.complete = false
      break
    }
    const url = tweetsUrl(profile.id, { maxResults: TWEET_PAGE, start, end, paginationToken: state.nextToken })
    let got: Got
    try {
      got = await xget(url, token)
    } catch (error) {
      const status = (error as { status?: number }).status
      if (status === 403 || status === 404) {
        state.done = true
        state.complete = true
        state.skipped = status === 404 ? 'missing' : 'unavailable'
        state.posts = []
        console.error(`Skip @${profile.handle}: HTTP ${status}.`)
        save(path, cp)
        return
      }
      throw error
    }
    state.requests++
    cp.stats.tweetRequests++
    const payload = got.body as { data?: ApiTweet[]; includes?: ApiIncludes; meta?: { next_token?: string } }
    const tweets = payload.data ?? []
    let oldest = ''
    for (const tweet of tweets) {
      const mapped = mapTweet(tweet, payload.includes)
      if (!mapped) continue
      resolveKnownHandles(mapped, ids)
      if (!state.posts.some((p) => p.id === mapped.id)) state.posts.push(mapped)
      if (!oldest || mapped.createdAt < oldest) oldest = mapped.createdAt
    }
    state.nextToken = payload.meta?.next_token ?? null
    const yearStart = `${cp.year}-01-01T00:00:00Z`
    const coveredTheYear = oldest !== '' && oldest < yearStart
    if (!state.nextToken || coveredTheYear) {
      state.done = true
      state.complete = state.posts.length < TWEET_CAP
    }
    save(path, cp)
    if (state.posts.length >= TWEET_CAP && state.nextToken && !coveredTheYear) {
      state.done = true
      state.complete = false
      save(path, cp)
      break
    }
  }
  console.log(`@${profile.handle}: ${state.posts.length} posts kept, ${state.requests} timeline calls${state.complete ? '' : ' (hit the 3,200 cap)'}.`)
}

function publish(cp: Checkpoint, outDir: string) {
  if (!cp.host) return
  const names = new Map<string, string>([[cp.host.handle.toLowerCase(), cp.host.handle]])
  for (const user of cp.followerList.users) names.set(user.handle.toLowerCase(), user.handle)
  const counted: CountedFollower[] = []
  for (const user of cp.followerList.users) {
    const state = cp.counts[user.id]
    if (!state?.done || state.skipped) continue
    const computed = computeUser(user, state.posts, {
      year: cp.year,
      through: cp.through,
      example: false,
      names,
      complete: state.complete,
    })
    if (computed.user.totals.posts < 1) continue
    counted.push({ profile: user, computed })
  }
  const { cohort, users } = buildCohort({
    host: cp.host,
    year: cp.year,
    through: cp.through,
    followersListed: cp.followerList.users.length,
    example: false,
    counted,
  })
  writeWrapped(outDir, cohort, users)
  console.log(`Wrote ${users.length} of ${cp.followerList.users.length} followers to ${outDir}.`)
}

async function main() {
  if (process.argv.includes('--help')) {
    console.log(`Usage: X_BEARER_TOKEN=... npm run fetch -- --limit 25
  --limit N     followers to finish this run (default 25, 0 rewrites files only)
  --host ID     account whose followers are indexed (default ${HOST_ID})
  --year YYYY   calendar year (default ${YEAR})
  --checkpoint  checkpoint path (default data/checkpoint.json)
  --out         directory for _cohort.js and {handle}.js (default data)`)
    return
  }
  const limit = Number(arg('--limit', '25'))
  if (!Number.isInteger(limit) || limit < 0) throw new Error('--limit must be a non-negative integer')
  const hostId = arg('--host', HOST_ID)
  const year = Number(arg('--year', String(YEAR)))
  const outDir = arg('--out', 'data')
  const checkpointPath = arg('--checkpoint', join(outDir, 'checkpoint.json'))
  const through = throughDate(year)
  mkdirSync(outDir, { recursive: true })
  const cp = load(checkpointPath, hostId, year, through)

  const queue = () =>
    cp.followerList.users.filter((user) => {
      const state = cp.counts[user.id]
      return !user.protected && !state?.done
    })
  const needsNetwork = !cp.host || !cp.followerList.done || (limit > 0 && queue().length > 0)
  const token = process.env.X_BEARER_TOKEN?.trim() ?? ''
  if (needsNetwork && !token) {
    throw new Error('Missing X_BEARER_TOKEN. Put an app-only bearer token in the environment. It is never written to disk.')
  }
  if (token) {
    await fetchHost(cp, token)
    save(checkpointPath, cp)
    await fetchFollowers(cp, token, checkpointPath)
    const batch = queue().slice(0, limit)
    console.log(`This batch: ${batch.length} follower${batch.length === 1 ? '' : 's'}. ${queue().length} still waiting. Listed ${cp.followerList.users.length}.`)
    for (const user of batch) {
      await fetchTimeline(cp, token, user, checkpointPath)
      save(checkpointPath, cp)
    }
  }
  publish(cp, outDir)
  const done = Object.values(cp.counts).filter((s) => s.done && !s.skipped).length
  console.log(
    `Calls so far: ${cp.stats.userRequests} user, ${cp.stats.followerRequests} follower pages, ${cp.stats.tweetRequests} timeline pages. Timelines finished: ${done}.`,
  )
  if (queue().length) console.log(`Run the same command again to count the next ${Math.min(limit || 25, queue().length)}.`)
}

main().catch((error: unknown) => {
  const message = error instanceof Error ? error.message : String(error)
  console.error(scrub(message, process.env.X_BEARER_TOKEN ?? ''))
  process.exitCode = 1
})
