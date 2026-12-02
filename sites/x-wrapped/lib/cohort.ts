import { shortDate } from './dates.ts'
import type { Computed } from './compute.ts'
import type { BoardRow, Cohort, Finding, Manifest, Pair, PersonRef, Profile, UserWrapped } from './types.ts'

const PERSONA_ORDER = ['The Reply Guy', 'The Curator', 'The All-Rounder', 'The Broadcaster', 'The Commentator', 'The Quiet Year']

export type CountedFollower = {
  profile: Profile
  computed: Computed
}

function person(p: Profile): PersonRef {
  return { handle: p.handle, name: p.name, avatar: p.avatar }
}

function row(p: Profile, value: number, extra: Partial<BoardRow> = {}): BoardRow {
  return { ...person(p), value, ...extra }
}

function top(rows: BoardRow[], n = 8): BoardRow[] {
  return rows
    .filter((r) => r.value > 0)
    .sort((a, b) => b.value - a.value || a.handle.localeCompare(b.handle))
    .slice(0, n)
}

function rankOf(score: number, scores: number[]): { rank: number; of: number } {
  const of = scores.length
  const rank = 1 + scores.filter((s) => s > score).length
  return { rank, of }
}

/**
 * Signature word: among words of 4+ letters used at least 4 times, pick the one with the
 * highest lift over the rest of this follower set. It has to be uncommon in the set
 * (used by at most a quarter of counted followers, and by fewer than half).
 */
function countOf(map: Map<string, number>, handle: string): number {
  const want = handle.toLowerCase()
  let n = 0
  for (const [key, value] of map) if (key.toLowerCase() === want) n += value
  return n
}

function signatureWords(group: CountedFollower[]): Map<string, { word: string; lift: number }> {
  const df = new Map<string, number>()
  const corpus = new Map<string, number>()
  let corpusN = 0
  for (const g of group) {
    let userN = 0
    for (const [, n] of g.computed.words) userN += n
    corpusN += userN
    for (const [w, n] of g.computed.words) {
      corpus.set(w, (corpus.get(w) ?? 0) + n)
      df.set(w, (df.get(w) ?? 0) + 1)
    }
  }
  const out = new Map<string, { word: string; lift: number }>()
  const people = group.length
  for (const g of group) {
    let userN = 0
    for (const n of g.computed.words.values()) userN += n
    if (!userN || !corpusN) continue
    let best: { word: string; lift: number } | null = null
    for (const [word, count] of g.computed.words) {
      if (word.length < 4 || count < 4) continue
      const users = df.get(word) ?? 1
      if (users > Math.max(2, Math.floor(people * 0.25))) continue
      const lift = (count / userN) / ((corpus.get(word) ?? count) / corpusN)
      if (!best || lift > best.lift || (lift === best.lift && count > (g.computed.words.get(best.word) ?? 0))) {
        best = { word, lift }
      }
    }
    if (best && best.lift >= 2) out.set(g.profile.handle, best)
  }
  return out
}

function findingsFor(g: CountedFollower, group: CountedFollower[]): Finding[] {
  const mine = g.computed.user
  const out: Finding[] = []

  let best: { handle: string; ab: number; ba: number } | null = null
  for (const other of group) {
    if (other.profile.handle === g.profile.handle) continue
    const ab = countOf(g.computed.repliesTo, other.profile.handle)
    const ba = countOf(other.computed.repliesTo, g.profile.handle)
    if (ab < 1 || ba < 1) continue
    const min = Math.min(ab, ba)
    if (!best || min > Math.min(best.ab, best.ba) || (min === Math.min(best.ab, best.ba) && ab + ba > best.ab + best.ba)) {
      best = { handle: other.profile.handle, ab, ba }
    }
  }
  const mutualMins = group.map((one) => {
    let m = 0
    for (const other of group) {
      if (other.profile.handle === one.profile.handle) continue
      const ab = countOf(one.computed.repliesTo, other.profile.handle)
      const ba = countOf(other.computed.repliesTo, one.profile.handle)
      if (ab > 0 && ba > 0) m = Math.max(m, Math.min(ab, ba))
    }
    return m
  })
  const mutualEligible = mutualMins.filter((n) => n > 0)
  if (best) {
    const min = Math.min(best.ab, best.ba)
    const { rank, of } = rankOf(min, mutualEligible)
    out.push({
      id: 'mutual',
      cat: 'people',
      kicker: 'It goes both ways',
      big: `@${best.handle}`,
      line: `You replied to them ${best.ab.toLocaleString('en-US')} times. They replied to you ${best.ba.toLocaleString('en-US')} times.`,
      rank,
      of,
      score: min / (min + 3),
    })
  }

  const sessions = group.map((one) => one.computed.user.session?.minutes ?? 0).filter((n) => n >= 30)
  if (mine.session && mine.session.minutes >= 30) {
    const { rank, of } = rankOf(mine.session.minutes, sessions)
    const h = Math.floor(mine.session.minutes / 60)
    const m = mine.session.minutes % 60
    out.push({
      id: 'marathon',
      cat: 'rhythm',
      kicker: 'Longest session',
      big: `${h}h ${String(m).padStart(2, '0')}m`,
      line: `On ${shortDate(mine.session.date)} you posted ${mine.session.posts.toLocaleString('en-US')} times without a break longer than 30 minutes.`,
      rank,
      of,
      score: mine.session.minutes / (mine.session.minutes + 90),
    })
  }

  const avgs = group
    .filter((one) => one.computed.user.started.posts >= 3)
    .map((one) => one.computed.user.started.replies / one.computed.user.started.posts)
  if (mine.started.posts >= 3) {
    const avg = mine.started.replies / mine.started.posts
    const { rank, of } = rankOf(avg, avgs)
    out.push({
      id: 'convo',
      cat: 'reach',
      kicker: 'Conversation starter',
      big: (Math.round(avg * 10) / 10).toString(),
      line: `replies on your average post. The ${mine.started.posts.toLocaleString('en-US')} posts you started drew ${mine.started.replies.toLocaleString('en-US')} replies between them.`,
      rank,
      of,
      score: avg / (avg + 2),
    })
  }

  return out.sort((a, b) => b.score - a.score || a.kicker.localeCompare(b.kicker)).slice(0, 3)
}

export function buildCohort(input: {
  host: Profile
  year: number
  through: string
  followersListed: number
  example: boolean
  counted: CountedFollower[]
}): { cohort: Cohort; users: UserWrapped[] } {
  const hostHandle = input.host.handle
  const group = input.counted
  const sig = signatureWords(group)

  const users = group.map((g) => {
    const user = g.computed.user
    user.findings = findingsFor(g, group)
    return user
  })

  const totals = {
    posts: 0,
    replies: 0,
    likes: 0,
    views: 0,
    words: 0,
    gifs: 0,
    photos: 0,
    laughs: 0,
    thanks: 0,
    caps: 0,
  }
  const byDay = new Map<string, number>()
  const personaCounts = new Map<string, number>()
  const wordSum = new Map<string, number>()
  const emojiSum = new Map<string, number>()
  const replied = new Map<string, { replies: number; from: number }>()

  for (const g of group) {
    const t = g.computed.user.totals
    totals.posts += t.posts
    totals.replies += t.replies
    totals.likes += t.likes
    totals.views += t.views
    totals.words += t.words
    totals.gifs += t.gifs
    totals.photos += t.photos
    totals.laughs += t.laughs
    totals.thanks += t.thanks
    totals.caps += t.caps
    for (const [d, n] of g.computed.user.days) byDay.set(d, (byDay.get(d) ?? 0) + n)
    const title = g.computed.user.persona.title
    personaCounts.set(title, (personaCounts.get(title) ?? 0) + 1)
    for (const [w, n] of g.computed.words) wordSum.set(w, (wordSum.get(w) ?? 0) + n)
    for (const [e, n] of g.computed.emojis) emojiSum.set(e, (emojiSum.get(e) ?? 0) + n)
    for (const [handle, n] of g.computed.repliesTo) {
      const cur = replied.get(handle) ?? { replies: 0, from: 0 }
      cur.replies += n
      cur.from += 1
      replied.set(handle, cur)
    }
  }

  let busiestDay: Cohort['busiestDay'] = null
  for (const [date, posts] of byDay) {
    if (!busiestDay || posts > busiestDay.posts) busiestDay = { date, posts }
  }

  const personas = [...personaCounts.entries()]
    .map(([title, count]) => ({ title, count }))
    .sort((a, b) => PERSONA_ORDER.indexOf(a.title) - PERSONA_ORDER.indexOf(b.title) || b.count - a.count)

  const words = [...wordSum.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .slice(0, 12)
    .map(([word, count]) => ({ word, count }))
  const emojis = [...emojiSum.entries()]
    .sort((a, b) => b[1] - a[1])
    .slice(0, 8)
    .map(([emoji, count]) => ({ emoji, count }))
  const repliedToMost = [...replied.entries()]
    .map(([handle, v]) => ({ handle, replies: v.replies, from: v.from }))
    .sort((a, b) => b.replies - a.replies || b.from - a.from || a.handle.localeCompare(b.handle))
    .slice(0, 8)

  const boards: Cohort['boards'] = {
    hostReplies: top(group.map((g) => row(g.profile, countOf(g.computed.repliesTo, hostHandle)))),
    hostReposts: top(group.map((g) => row(g.profile, countOf(g.computed.repostsOf, hostHandle)))),
    posts: top(group.map((g) => row(g.profile, g.computed.user.totals.posts, { note: g.computed.user.persona.title }))),
    streak: top(group.map((g) => row(g.profile, g.computed.user.streak?.days ?? 0))),
    topPost: top(
      group.map((g) => {
        const p = g.computed.user.topPosts.byLikes[0]
        return row(g.profile, p?.likes ?? 0, { text: p?.text ?? '', url: p?.url ?? null })
      }),
    ),
    views: top(group.map((g) => row(g.profile, g.computed.user.totals.views))),
    likes: top(group.map((g) => row(g.profile, g.computed.user.totals.likes))),
    circle: top(group.map((g) => row(g.profile, g.computed.user.totals.circle))),
    burst: top(group.map((g) => row(g.profile, g.computed.user.burst.count, { note: shortDate(g.computed.user.burst.date) }))),
    session: top(
      group.map((g) =>
        row(g.profile, g.computed.user.session?.minutes ?? 0, {
          note: g.computed.user.session
            ? `${g.computed.user.session.posts.toLocaleString('en-US')} posts, ${shortDate(g.computed.user.session.date)}`
            : '',
        }),
      ),
    ),
    gifs: top(group.map((g) => row(g.profile, g.computed.user.totals.gifs))),
    laughs: top(group.map((g) => row(g.profile, g.computed.user.totals.laughs))),
    thanks: top(group.map((g) => row(g.profile, g.computed.user.totals.thanks))),
    wife: top(group.map((g) => row(g.profile, g.computed.user.totals.wife))),
  }

  const pairs: Pair[] = []
  for (let i = 0; i < group.length; i++) {
    for (let j = i + 1; j < group.length; j++) {
      const a = group[i]
      const b = group[j]
      const ab = countOf(a.computed.repliesTo, b.profile.handle)
      const ba = countOf(b.computed.repliesTo, a.profile.handle)
      if (ab > 0 && ba > 0) pairs.push({ a: person(a.profile), b: person(b.profile), ab, ba })
    }
  }
  pairs.sort((p, q) => Math.min(q.ab, q.ba) - Math.min(p.ab, p.ba) || q.ab + q.ba - (p.ab + p.ba))

  const signatureWordsList = [...sig.entries()]
    .map(([handle, s]) => ({ handle, word: s.word, lift: s.lift }))
    .sort((a, b) => b.lift - a.lift || a.handle.localeCompare(b.handle))
    .slice(0, 48)
    .map(({ handle, word }) => ({ handle, word }))

  const cohort: Cohort = {
    example: input.example,
    host: input.host.handle,
    hostId: input.host.id,
    hostName: input.host.name,
    year: input.year,
    tz: 'America/Los_Angeles',
    through: input.through,
    followersListed: input.followersListed,
    counted: users.length,
    totals,
    busiestDay,
    personas,
    words,
    emojis,
    repliedToMost,
    boards,
    pairs: pairs.slice(0, 8),
    signatureWords: signatureWordsList,
    people: users
      .map((u) => ({ handle: u.handle, name: u.name, avatar: u.avatar, persona: u.persona.title, posts: u.totals.posts }))
      .sort((a, b) => a.handle.localeCompare(b.handle)),
  }

  return { cohort, users }
}

export function manifestOf(cohort: Cohort, users: UserWrapped[]): Manifest {
  const handles: Manifest['handles'] = {}
  for (const u of users) {
    handles[u.handle.toLowerCase()] = {
      name: u.name,
      persona: u.persona.title,
      posts: u.totals.posts,
      example: u.example,
    }
  }
  return {
    example: cohort.example,
    host: cohort.host,
    hostName: cohort.hostName,
    year: cohort.year,
    counted: cohort.counted,
    followersListed: cohort.followersListed,
    posts: cohort.totals.posts,
    views: cohort.totals.views,
    handles,
  }
}
