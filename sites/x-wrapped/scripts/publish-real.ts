import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { buildCohort, type CountedFollower } from '../lib/cohort.ts'
import { computeUser } from '../lib/compute.ts'
import { HOST_HANDLE, HOST_ID, YEAR } from '../lib/constants.ts'
import { todayPacific } from '../lib/dates.ts'
import type { PostType, Profile, RawPost } from '../lib/types.ts'
import { writeWrapped } from '../lib/write.ts'

type NormPost = {
  id: string
  text?: string
  createdAt: string
  metrics?: { likes?: number; views?: number; replies?: number; reposts?: number; quotes?: number; bookmarks?: number }
  media?: { key?: string; type?: string }[]
  hashtags?: string[]
  mentions?: string[]
  link?: boolean
  referenced?: { type?: string; id?: string }[]
  inReplyToUserId?: string | null
}

type NormFile = {
  id: string
  handle: string
  done?: boolean
  complete?: boolean
  skipped?: string | null
  requests?: number
  users?: Record<string, string>
  posts?: NormPost[]
}

type Follower = Profile & { tweetCount?: number }

function classify(post: NormPost): PostType {
  const refs = post.referenced ?? []
  const text = post.text ?? ''
  if (refs.some((r) => r.type === 'retweeted') || /^RT @[A-Za-z0-9_]{1,15}\b/.test(text)) return 'repost'
  if (refs.some((r) => r.type === 'quoted')) return 'quote'
  if (refs.some((r) => r.type === 'replied_to') || post.inReplyToUserId) return 'reply'
  return 'original'
}

function toRaw(post: NormPost, names: Map<string, string>): RawPost {
  const type = classify(post)
  const media = post.media ?? []
  const replyToId = type === 'reply' ? post.inReplyToUserId ?? null : null
  let repostOfHandle: string | null = null
  if (type === 'repost') {
    const match = (post.text ?? '').match(/^RT @([A-Za-z0-9_]{1,15})\b/)
    repostOfHandle = match?.[1] ?? null
  }
  return {
    id: post.id,
    text: post.text ?? '',
    createdAt: post.createdAt,
    type,
    likes: post.metrics?.likes ?? 0,
    views: post.metrics?.views ?? 0,
    replies: post.metrics?.replies ?? 0,
    reposts: post.metrics?.reposts ?? 0,
    quotes: post.metrics?.quotes ?? 0,
    bookmarks: post.metrics?.bookmarks ?? 0,
    photos: media.filter((m) => m.type === 'photo').length,
    gifs: media.filter((m) => m.type === 'animated_gif').length,
    videos: media.filter((m) => m.type === 'video').length,
    link: !!post.link,
    replyToId,
    replyToHandle: replyToId ? names.get(replyToId) ?? null : null,
    quotedHandle: null,
    repostOfHandle,
    mentions: post.mentions ?? [],
    hashtags: post.hashtags ?? [],
  }
}

const root = 'data'
const cache = join(root, 'cache')
const followers = JSON.parse(readFileSync(join(cache, 'followers.json'), 'utf8')) as Follower[]
const normDir = join(cache, 'norm')
const normFiles = existsSync(normDir) ? readdirSync(normDir).filter((n) => n.endsWith('.json')) : []

const byId = new Map(followers.map((f) => [f.id, f]))
const names = new Map<string, string>([[HOST_HANDLE.toLowerCase(), HOST_HANDLE]])
for (const f of followers) names.set(f.handle.toLowerCase(), f.handle)
const idNames = new Map<string, string>([[HOST_ID, HOST_HANDLE]])

let requests = 0
const doneIds: string[] = []
const loaded: NormFile[] = []
for (const file of normFiles) {
  const norm = JSON.parse(readFileSync(join(normDir, file), 'utf8')) as NormFile
  if (!norm.done) continue
  loaded.push(norm)
  doneIds.push(norm.id)
  requests += norm.requests ?? 0
  for (const [id, handle] of Object.entries(norm.users ?? {})) {
    if (typeof handle !== 'string' || !handle) continue
    idNames.set(id, handle)
    names.set(handle.toLowerCase(), handle)
  }
}
const counted: CountedFollower[] = []
for (const norm of loaded) {
  // Incomplete pages stay out of the rankings. A timeline is publishable once
  // the year is covered or the 3,200-post cap is hit (complete may be false).
  if (norm.skipped || norm.done === false) continue
  const profile = byId.get(norm.id)
  if (!profile) continue
  const posts = (norm.posts ?? []).map((p) => toRaw(p, idNames))
  const computed = computeUser(profile, posts, {
    year: YEAR,
    through: todayPacific(),
    example: false,
    names,
    complete: norm.complete !== false,
  })
  if (computed.user.totals.posts < 1) continue
  counted.push({ profile, computed })
}

const host: Profile = {
  id: HOST_ID,
  handle: HOST_HANDLE,
  name: 'Drake Thomsen 🏙',
  avatar: 'https://pbs.twimg.com/profile_images/2107508739343355904/2stQqU0-_400x400.jpg',
  banner: 'https://pbs.twimg.com/profile_banners/796393355974443008/1789163024',
  bio: "ΦΜΑ Fall '17, Now: GTM & AI Automation @MistralAI | All opinions are my own | Likes/RT ≠ endorsement | @thomsendrake everywhere",
  verified: false,
  followers: followers.length,
  protected: false,
}

const { cohort, users } = buildCohort({
  host,
  year: YEAR,
  through: todayPacific(),
  followersListed: followers.length,
  example: false,
  counted,
})
writeWrapped(root, cohort, users)

const protectedN = followers.filter((f) => f.protected).length
const silent = followers.filter((f) => !f.protected && (f.tweetCount ?? 0) === 0).length
const queue = followers.filter((f) => !f.protected && (f.tweetCount ?? 0) > 0)
const done = new Set(doneIds)
const remaining = queue.filter((f) => !done.has(f.id))
const progress = {
  version: 1,
  hostId: HOST_ID,
  hostHandle: HOST_HANDLE,
  year: YEAR,
  through: todayPacific(),
  followerScan: { done: true, listed: followers.length, protected: protectedN, noPostsOnProfile: silent, timelinesQueued: queue.length },
  timelinesFinished: doneIds.length,
  countedWithPosts: users.length,
  remainingIds: remaining.map((f) => f.id),
  calls: { userLookups: 2, followerPages: 2, timelinePages: requests },
}
writeFileSync(join(cache, 'progress.json'), `${JSON.stringify(progress, null, 2)}\n`)
console.log(`Listed ${followers.length}. Counted ${users.length} with 2026 posts. Timelines finished ${doneIds.length}. Remaining ${remaining.length}. Timeline calls recorded ${requests}.`)
