import { BURST_WINDOW_MS, SESSION_GAP_MS, TZ } from './constants.ts'
import { addDays, daysBetween, eachDate, hourLabel, monthLabel, utcParts, weekdayIndex, zonedParts } from './dates.ts'
import { classify, percentShares } from './persona.ts'
import { bump, countThanks, emojisIn, isCaps, isLaugh, mentionsWife, tokens, topPairs, wordCount } from './text.ts'
import type { Badge, PostRef, Profile, RawPost, UserWrapped } from './types.ts'

export type Computed = {
  user: UserWrapped
  repliesTo: Map<string, number>
  repostsOf: Map<string, number>
  words: Map<string, number>
  emojis: Map<string, number>
}

type Options = {
  year: number
  through: string
  example: boolean
  /** lowercase handle → display handle */
  names: Map<string, string>
  complete: boolean
}

const EMPTY_HEAT = () => Array.from({ length: 7 }, () => Array.from({ length: 24 }, () => 0))

function canon(names: Map<string, string>, handle: string | null): string | null {
  if (!handle) return null
  return names.get(handle.toLowerCase()) ?? handle
}

function refOf(p: RawPost, date: string): PostRef {
  return {
    id: p.id,
    url: p.id.startsWith('example-') ? null : `https://x.com/i/status/${p.id}`,
    text: p.text.replace(/\s+/g, ' ').trim(),
    date,
    type: p.type,
    likes: p.likes,
    views: p.views,
    replies: p.replies,
    retweets: p.reposts,
    quotes: p.quotes,
    bookmarks: p.bookmarks,
    replyTo: p.replyToHandle,
    quoted: p.quotedHandle,
  }
}

function median(values: number[]): number {
  if (!values.length) return 0
  const s = [...values].sort((a, b) => a - b)
  const mid = Math.floor(s.length / 2)
  return s.length % 2 ? s[mid] : Math.round((s[mid - 1] + s[mid]) / 2)
}

function round1(n: number): number {
  return Math.round(n * 10) / 10
}

function badges(input: {
  posts: number
  authored: number
  likes: number
  topLikes: number
  activeDays: number
  daysInGrid: number
  streak: number
  gifs: number
  circle: number
  photoPosts: number
  selfReplies: number
}): Badge[] {
  const out: Badge[] = []
  if (input.likes > 0 && input.topLikes / input.likes >= 0.4) {
    const pct = Math.round((input.topLikes / input.likes) * 100)
    out.push({
      id: 'one-hit',
      title: 'One-Hit Wonder',
      blurb: `One post earned ${pct}% of all your likes this year.`,
      score: Math.round((input.topLikes / input.likes) * 100) / 50,
    })
  }
  if (input.topLikes >= 500) {
    out.push({
      id: 'viral',
      title: 'Went Viral',
      blurb: `A single post reached ${input.topLikes.toLocaleString('en-US')} likes.`,
      score: Math.min(1.5, input.topLikes / 10000),
    })
  }
  if (input.daysInGrid > 0 && input.activeDays / input.daysInGrid >= 0.8) {
    out.push({
      id: 'metronome',
      title: 'The Metronome',
      blurb: `You posted on ${input.activeDays} of ${input.daysInGrid} days.`,
      score: input.activeDays / input.daysInGrid,
    })
  }
  if (input.streak >= 14) {
    out.push({
      id: 'streak',
      title: 'Iron Streak',
      blurb: `${input.streak} days in a row without missing one.`,
      score: Math.min(1.2, input.streak / 100),
    })
  }
  if (input.gifs >= 8) {
    out.push({
      id: 'gif',
      title: 'GIF Dealer',
      blurb: `You answered with a GIF ${input.gifs.toLocaleString('en-US')} times.`,
      score: Math.min(1, input.gifs / 40),
    })
  }
  if (input.circle >= 8) {
    out.push({
      id: 'socialite',
      title: 'The Socialite',
      blurb: `You replied to ${input.circle.toLocaleString('en-US')} different people.`,
      score: Math.min(1, input.circle / 40),
    })
  }
  if (input.authored > 0 && input.photoPosts >= 4 && input.photoPosts / input.authored >= 0.3) {
    out.push({
      id: 'photographer',
      title: 'The Photographer',
      blurb: `${input.photoPosts} of your ${input.authored.toLocaleString('en-US')} own posts carried a photo.`,
      score: input.photoPosts / input.authored,
    })
  }
  if (input.selfReplies >= 5) {
    out.push({
      id: 'threads',
      title: 'Thread Weaver',
      blurb: `You replied to your own posts ${input.selfReplies.toLocaleString('en-US')} times.`,
      score: Math.min(1, input.selfReplies / 30),
    })
  }
  return out.sort((a, b) => b.score - a.score || a.title.localeCompare(b.title))
}

function longestStreak(dates: string[]): { days: number; start: string; end: string } | null {
  if (!dates.length) return null
  let best = { days: 1, start: dates[0], end: dates[0] }
  let run = 1
  let start = dates[0]
  for (let i = 1; i < dates.length; i++) {
    if (daysBetween(dates[i - 1], dates[i]) === 1) {
      run++
      if (run > best.days) best = { days: run, start, end: dates[i] }
    } else {
      run = 1
      start = dates[i]
    }
  }
  return best
}

function longestGap(first: string, last: string, have: Set<string>): { days: number; start: string; end: string } | null {
  let best: { days: number; start: string; end: string } | null = null
  let gapStart: string | null = null
  let gapDays = 0
  for (let d = first; d <= last; d = addDays(d, 1)) {
    if (have.has(d)) {
      if (gapDays > (best?.days ?? 0)) best = { days: gapDays, start: gapStart!, end: addDays(d, -1) }
      gapStart = null
      gapDays = 0
    } else {
      if (!gapStart) gapStart = d
      gapDays++
    }
  }
  return best && best.days > 0 ? best : null
}

function fastestHour(times: number[]): { count: number; at: number } {
  if (!times.length) return { count: 0, at: 0 }
  const s = [...times].sort((a, b) => a - b)
  let best = 1
  let at = s[0]
  let j = 0
  for (let i = 0; i < s.length; i++) {
    while (s[i] - s[j] >= BURST_WINDOW_MS) j++
    const n = i - j + 1
    if (n > best) {
      best = n
      at = s[j]
    }
  }
  return { count: best, at }
}

function longestSession(times: number[]): { minutes: number; posts: number; at: number } | null {
  if (times.length < 2) return null
  const s = [...times].sort((a, b) => a - b)
  let best: { minutes: number; posts: number; at: number } | null = null
  let start = 0
  for (let i = 1; i <= s.length; i++) {
    const broke = i === s.length || s[i] - s[i - 1] > SESSION_GAP_MS
    if (!broke) continue
    const posts = i - start
    const minutes = Math.round((s[i - 1] - s[start]) / 60000)
    if (posts >= 2 && minutes > 0 && (!best || minutes > best.minutes || (minutes === best.minutes && posts > best.posts))) {
      best = { minutes, posts, at: s[start] }
    }
    start = i
  }
  return best
}

export function computeUser(profile: Profile, posts: RawPost[], opt: Options): Computed {
  const names = opt.names
  const kept = posts
    .map((p) => ({ p, z: zonedParts(p.createdAt) }))
    .filter(({ z }) => z.date >= `${opt.year}-01-01` && z.date <= opt.through && z.date.slice(0, 4) === String(opt.year))
    .sort((a, b) => a.p.createdAt.localeCompare(b.p.createdAt) || a.p.id.localeCompare(b.p.id))

  const repliesTo = new Map<string, number>()
  const repostsOf = new Map<string, number>()
  const mentions = new Map<string, number>()
  const quoted = new Map<string, number>()
  const words = new Map<string, number>()
  const emojis = new Map<string, number>()
  const hashtags = new Map<string, number>()
  const dayCounts = new Map<string, number>()
  const hours = Array.from({ length: 24 }, () => 0)
  const weekdays = Array.from({ length: 7 }, () => 0)
  const heatmap = EMPTY_HEAT()
  const heatmapUtc = EMPTY_HEAT()

  let originals = 0
  let replies = 0
  let quotePosts = 0
  let retweets = 0
  let likes = 0
  let views = 0
  let repliesReceived = 0
  let retweetsReceived = 0
  let quotesReceived = 0
  let bookmarks = 0
  let wordTotal = 0
  let chars = 0
  let photos = 0
  let photoPosts = 0
  let gifs = 0
  let videos = 0
  let linkPosts = 0
  let laughs = 0
  let thanks = 0
  let wife = 0
  let caps = 0
  let selfReplies = 0
  let startedPosts = 0
  let startedReplies = 0
  const likeSamples: number[] = []
  const authoredRefs: PostRef[] = []
  const times: number[] = []

  for (const { p, z } of kept) {
    dayCounts.set(z.date, (dayCounts.get(z.date) ?? 0) + 1)
    hours[z.hour]++
    const dow = weekdayIndex(z.date)
    weekdays[dow]++
    heatmap[dow][z.hour]++
    const utc = utcParts(p.createdAt)
    heatmapUtc[utc.weekday][utc.hour]++
    times.push(new Date(p.createdAt).getTime())

    if (p.type === 'original') originals++
    else if (p.type === 'reply') replies++
    else if (p.type === 'quote') quotePosts++
    else retweets++

    const replyHandle = canon(names, p.replyToHandle)
    if (p.type === 'reply' && replyHandle) bump(repliesTo, replyHandle)
    if (p.type === 'reply' && p.replyToId && p.replyToId === profile.id) selfReplies++
    const repostHandle = canon(names, p.repostOfHandle)
    if (p.type === 'repost' && repostHandle) bump(repostsOf, repostHandle)
    const quoteHandle = canon(names, p.quotedHandle)
    if (p.type === 'quote' && quoteHandle) bump(quoted, quoteHandle)
    for (const m of p.mentions) {
      const h = canon(names, m)
      if (h) bump(mentions, h)
    }
    for (const tag of p.hashtags) bump(hashtags, tag.startsWith('#') ? tag : `#${tag}`)

    photos += p.photos
    gifs += p.gifs
    videos += p.videos
    if (p.photos) photoPosts++
    if (p.link) linkPosts++
    if (isLaugh(p.text)) laughs++

    if (p.type !== 'repost') {
      likes += p.likes
      views += p.views
      repliesReceived += p.replies
      retweetsReceived += p.reposts
      quotesReceived += p.quotes
      bookmarks += p.bookmarks
      likeSamples.push(p.likes)
      const text = p.text
      wordTotal += wordCount(text)
      chars += [...text].length
      thanks += countThanks(text)
      if (mentionsWife(text)) wife++
      if (isCaps(text)) caps++
      for (const w of tokens(text)) bump(words, w)
      for (const e of emojisIn(text)) bump(emojis, e)
      authoredRefs.push(refOf({ ...p, replyToHandle: replyHandle, quotedHandle: quoteHandle }, z.date))
      if (p.type === 'original' || p.type === 'quote') {
        startedPosts++
        startedReplies += p.replies
      }
    }
  }

  const postsN = kept.length
  const authored = originals + replies + quotePosts
  const grid = eachDate(`${opt.year}-01-01`, opt.through)
  const days: [string, number][] = grid.map((d) => [d, dayCounts.get(d) ?? 0])
  const activeDates = [...dayCounts.keys()].sort()
  const activeDays = activeDates.length
  const streak = longestStreak(activeDates)
  const gap = activeDates.length >= 2 ? longestGap(activeDates[0], activeDates[activeDates.length - 1], new Set(activeDates)) : null
  const burstHit = fastestHour(times)
  const sessionHit = longestSession(times)
  const burstDate = burstHit.count ? zonedParts(new Date(burstHit.at).toISOString()).date : opt.through
  const [oPct, rPct, qPct, rtPct] = percentShares([originals, replies, quotePosts, retweets], postsN)

  let bestHour = 0
  hours.forEach((n, h) => {
    if (n > hours[bestHour]) bestHour = h
  })
  let bestDow = 0
  weekdays.forEach((n, d) => {
    if (n > weekdays[bestDow]) bestDow = d
  })
  let busiest: { date: string; count: number } | null = null
  for (const [date, count] of days) {
    if (!busiest || count > busiest.count) busiest = { date, count }
  }
  if (!postsN) busiest = null

  const lastMonth = Number(opt.through.slice(5, 7))
  const months = []
  let bestMonth: string | null = null
  let bestMonthPosts = -1
  for (let m = 1; m <= lastMonth; m++) {
    const key = `${opt.year}-${String(m).padStart(2, '0')}`
    const inMonth = kept.filter(({ z }) => z.date.startsWith(key))
    const stat = {
      month: key,
      label: monthLabel(m),
      posts: inMonth.length,
      originals: inMonth.filter(({ p }) => p.type === 'original').length,
      replies: inMonth.filter(({ p }) => p.type === 'reply').length,
      quotes: inMonth.filter(({ p }) => p.type === 'quote').length,
      retweets: inMonth.filter(({ p }) => p.type === 'repost').length,
      likes: inMonth.filter(({ p }) => p.type !== 'repost').reduce((s, { p }) => s + p.likes, 0),
      views: inMonth.filter(({ p }) => p.type !== 'repost').reduce((s, { p }) => s + p.views, 0),
      topPost: null as PostRef | null,
    }
    const top = inMonth
      .filter(({ p }) => p.type !== 'repost')
      .sort((a, b) => b.p.likes - a.p.likes)[0]
    stat.topPost = top ? refOf({ ...top.p, replyToHandle: canon(names, top.p.replyToHandle), quotedHandle: canon(names, top.p.quotedHandle) }, top.z.date) : null
    if (stat.posts > bestMonthPosts) {
      bestMonthPosts = stat.posts
      bestMonth = stat.label
    }
    months.push(stat)
  }

  const by = (key: keyof PostRef) =>
    [...authoredRefs].sort((a, b) => (b[key] as number) - (a[key] as number) || a.date.localeCompare(b.date)).slice(0, 5)
  const topLikes = authoredRefs.reduce((m, p) => Math.max(m, p.likes), 0)

  const dayNames = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
  let chronotype: UserWrapped['chronotype']
  {
    let night = 0
    let morning = 0
    let day = 0
    hours.forEach((c, h) => {
      if (h >= 22 || h < 5) night += c
      else if (h < 11) morning += c
      else day += c
    })
    const shareOf = (n: number) => (postsN ? Math.round((n / postsN) * 100) : 0)
    if (day >= morning && day >= night) {
      chronotype = { id: 'day', title: 'Daytime Poster', share: shareOf(day), blurb: 'Most of your posts went out between 11am and 10pm.' }
    } else if (morning >= night) {
      chronotype = { id: 'morning', title: 'Early Poster', share: shareOf(morning), blurb: 'Most of your posts went out between 5am and 11am.' }
    } else {
      chronotype = { id: 'night', title: 'Night Poster', share: shareOf(night), blurb: 'Most of your posts went out between 10pm and 5am.' }
    }
  }

  const list = (map: Map<string, number>, n: number) => topPairs(map, n).map(({ key, count }) => ({ handle: key, count }))

  const user: UserWrapped = {
    example: opt.example,
    handle: profile.handle,
    name: profile.name,
    avatar: profile.avatar,
    banner: profile.banner,
    bio: profile.bio,
    verified: profile.verified,
    followers: profile.followers,
    year: opt.year,
    tz: TZ,
    through: opt.through,
    range: {
      first: activeDates[0] ?? `${opt.year}-01-01`,
      last: activeDates[activeDates.length - 1] ?? opt.through,
    },
    totals: {
      posts: postsN,
      originals,
      replies,
      quotes: quotePosts,
      retweets,
      authored,
      likes,
      views,
      repliesReceived,
      retweetsReceived,
      quotesReceived,
      bookmarks,
      words: wordTotal,
      chars,
      mediaPosts: kept.filter(({ p }) => p.photos || p.gifs || p.videos).length,
      photos,
      photoPosts,
      gifs,
      videos,
      linkPosts,
      activeDays,
      medianLikes: median(likeSamples),
      avgLikes: authored ? round1(likes / authored) : 0,
      laughs,
      thanks,
      wife,
      caps,
      selfReplies,
      circle: repliesTo.size,
    },
    mix: { originals: oPct, replies: rPct, quotes: qPct, retweets: rtPct },
    persona: classify(originals, replies, quotePosts, retweets),
    badges: badges({
      posts: postsN,
      authored,
      likes,
      topLikes,
      activeDays,
      daysInGrid: grid.length,
      streak: streak?.days ?? 0,
      gifs,
      circle: repliesTo.size,
      photoPosts,
      selfReplies,
    }),
    findings: [],
    complete: opt.complete,
    chronotype,
    months,
    days,
    heatmap,
    heatmapUtc,
    hours,
    weekdays,
    busiestDay: busiest && busiest.count > 0 ? busiest : null,
    busiestHour: postsN ? { hour: bestHour, label: hourLabel(bestHour), count: hours[bestHour] } : null,
    busiestWeekday: postsN ? { day: dayNames[bestDow], count: weekdays[bestDow] } : null,
    bestMonth: postsN ? bestMonth : null,
    streak,
    longestGap: gap,
    burst: { count: burstHit.count, date: burstDate },
    session: sessionHit
      ? { minutes: sessionHit.minutes, posts: sessionHit.posts, date: zonedParts(new Date(sessionHit.at).toISOString()).date }
      : null,
    topPosts: { byLikes: by('likes'), byViews: by('views'), byReplies: by('replies'), byBookmarks: by('bookmarks') },
    firstPost: kept.length ? refOf(kept[0].p, kept[0].z.date) : null,
    longestPost: authoredRefs.slice().sort((a, b) => b.text.length - a.text.length)[0] ?? null,
    people: { repliedTo: list(repliesTo, 10), mentioned: list(mentions, 10), quoted: list(quoted, 10), retweeted: list(repostsOf, 10) },
    words: topPairs(words, 24).map(({ key, count }) => ({ word: key, count })),
    emojis: topPairs(emojis, 10).map(({ key, count }) => ({ emoji: key, count })),
    hashtags: topPairs(hashtags, 10).map(({ key, count }) => ({ tag: key, count })),
    averages: {
      postsPerActiveDay: activeDays ? round1(postsN / activeDays) : 0,
      charsPerPost: authored ? Math.round(chars / authored) : 0,
      viewsPerPost: authored ? Math.round(views / authored) : 0,
    },
    started: { posts: startedPosts, replies: startedReplies },
  }

  return { user, repliesTo, repostsOf, words, emojis }
}
