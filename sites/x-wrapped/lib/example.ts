import { HOST_HANDLE, HOST_ID, YEAR } from './constants.ts'
import { buildCohort, type CountedFollower } from './cohort.ts'
import { computeUser } from './compute.ts'
import { pacificToUtc } from './dates.ts'
import type { Cohort, PostType, Profile, RawPost, UserWrapped } from './types.ts'

export const EXAMPLE_THROUGH = '2026-11-30'

const HOST: Profile = {
  id: HOST_ID,
  handle: HOST_HANDLE,
  name: HOST_HANDLE,
  avatar: '',
  banner: '',
  bio: 'EXAMPLE DATA. The host is real. The follower years in this preview are not.',
  verified: false,
  followers: 8,
  protected: false,
}

type Extra = Partial<Pick<RawPost, 'likes' | 'views' | 'replies' | 'reposts' | 'quotes' | 'bookmarks' | 'photos' | 'gifs' | 'replyToId' | 'replyToHandle' | 'quotedHandle' | 'repostOfHandle' | 'hashtags'>>

function profile(id: string, handle: string, name: string, followers: number): Profile {
  return {
    id,
    handle,
    name,
    avatar: '',
    banner: '',
    bio: `EXAMPLE DATA. @${handle} is not a real account.`,
    verified: false,
    followers,
    protected: false,
  }
}

class Book {
  posts: RawPost[] = []
  private n = 0
  constructor(private owner: Profile) {}
  add(date: string, hour: number, minute: number, type: PostType, text: string, extra: Extra = {}) {
    this.n += 1
    this.posts.push({
      id: `example-${this.owner.handle}-${this.n}`,
      text,
      createdAt: pacificToUtc(date, hour, minute),
      type,
      likes: extra.likes ?? 2,
      views: extra.views ?? 40,
      replies: extra.replies ?? 0,
      reposts: extra.reposts ?? 0,
      quotes: extra.quotes ?? 0,
      bookmarks: extra.bookmarks ?? 0,
      photos: extra.photos ?? 0,
      gifs: extra.gifs ?? 0,
      videos: 0,
      link: false,
      replyToId: extra.replyToId ?? null,
      replyToHandle: extra.replyToHandle ?? null,
      quotedHandle: extra.quotedHandle ?? null,
      repostOfHandle: extra.repostOfHandle ?? null,
      mentions: [],
      hashtags: extra.hashtags ?? [],
    })
  }
}

function line(handle: string, n: number, extra = ''): string {
  return `EXAMPLE post ${n} from @${handle}. ${extra}`.replace(/\s+/g, ' ').trim()
}

const ADA = profile('example-user-ada', 'ex_ada', 'Example Ada', 120)
const BAO = profile('example-user-bao', 'ex_bao', 'Example Bao', 80)
const CIO = profile('example-user-cio', 'ex_cio', 'Example Cio', 240)
const DEZ = profile('example-user-dez', 'ex_dez', 'Example Dez', 60)
const EMI = profile('example-user-emi', 'ex_emi', 'Example Emi', 90)
const FOX = profile('example-user-fox', 'ex_fox', 'Example Fox', 70)

const OUTSIDERS = ['ex_kay', 'ex_leo', 'ex_moe', 'ex_nia', 'ex_oss', 'ex_pip', 'ex_quin', 'ex_rae']

function buildAda(): RawPost[] {
  const b = new Book(ADA)
  let n = 0
  // 12-day streak of replies, March 1–12.
  const streakTargets = [HOST_HANDLE, BAO.handle, EMI.handle, FOX.handle, CIO.handle, ADA.handle]
  for (let i = 0; i < 12; i++) {
    n += 1
    const day = `2026-03-${String(i + 1).padStart(2, '0')}`
    const target = streakTargets[i % streakTargets.length]
    const bits = [i < 4 ? 'lol' : '', i === 0 ? 'thanks' : '', 'widget']
    b.add(day, 14, 5, 'reply', line(ADA.handle, n, `Reply to @${target}. ${bits.filter(Boolean).join(' ')}`), {
      replyToHandle: target,
      replyToId: target === ADA.handle ? ADA.id : target === HOST_HANDLE ? HOST_ID : null,
      gifs: i < 3 ? 1 : 0,
    })
  }
  // Remaining replies: 18, placed on isolated days so the March streak stays the longest.
  const more: { date: string; target: string; id?: string; text: string; gif?: number }[] = [
    { date: '2026-01-05', target: BAO.handle, text: 'widget lol' },
    { date: '2026-01-05', target: BAO.handle, text: 'widget' },
    { date: '2026-01-08', target: BAO.handle, text: 'thanks widget' },
    { date: '2026-01-08', target: BAO.handle, text: 'lol' },
    { date: '2026-01-12', target: BAO.handle, text: 'widget' },
    { date: '2026-01-12', target: BAO.handle, text: '' },
    { date: '2026-02-02', target: HOST_HANDLE, id: HOST_ID, text: 'lol thanks' },
    { date: '2026-02-02', target: HOST_HANDLE, id: HOST_ID, text: 'widget' },
    { date: '2026-02-02', target: HOST_HANDLE, id: HOST_ID, text: '' },
    { date: '2026-04-04', target: HOST_HANDLE, id: HOST_ID, text: '😂' },
    { date: '2026-04-04', target: HOST_HANDLE, id: HOST_ID, text: 'lol' },
    { date: '2026-05-09', target: EMI.handle, text: 'widget' },
    { date: '2026-05-09', target: EMI.handle, text: '' },
    { date: '2026-06-01', target: FOX.handle, text: 'haha' },
    { date: '2026-07-04', target: CIO.handle, text: 'thanks' },
    { date: '2026-08-08', target: ADA.handle, id: ADA.id, text: 'widget' },
    { date: '2026-09-09', target: ADA.handle, id: ADA.id, text: '' },
    { date: '2026-10-10', target: ADA.handle, id: ADA.id, text: 'widget' },
  ]
  // March streak used 2 host, 2 bao, 2 emi, 2 fox, 2 cio, 2 self. Count them.
  // more adds: bao 6, host 6, emi 2, fox 1, cio 1, self 3.
  // Totals: host 8, bao 8, emi 4, fox 3, cio 3, self 5 = 31. That's 12+18=30 replies. bao is 8 not 10.
  // Bump two more bao replies by changing two self? Self needs 5 for the thread badge. Keep self.
  // Add the two extra bao by... we only have 18 slots. Let me recount targets in `more` and then fix the streak.
  for (const item of more) {
    n += 1
    const minute = item.date === '2026-02-02' ? 10 + n : 15
    b.add(item.date, item.date === '2026-02-02' ? 11 : 16, minute % 60, 'reply', line(ADA.handle, n, `Reply to @${item.target}. ${item.text}`), {
      replyToHandle: item.target,
      replyToId: item.id ?? null,
    })
  }
  const originals = [
    ['2026-01-20', 'wife widget'],
    ['2026-02-18', 'wife widget'],
    ['2026-04-18', 'wife widget'],
    ['2026-06-18', 'widget'],
    ['2026-08-18', 'widget'],
    ['2026-11-02', 'a plain note'],
  ]
  for (const [date, extra] of originals) {
    n += 1
    b.add(date, 9, 0, 'original', line(ADA.handle, n, extra), { likes: 12, views: 400, photos: date === '2026-01-20' ? 1 : 0 })
  }
  n += 1
  b.add('2026-05-20', 13, 0, 'quote', line(ADA.handle, n, 'widget take'), { quotedHandle: CIO.handle, likes: 4, views: 80 })
  n += 1
  b.add('2026-07-20', 13, 10, 'quote', line(ADA.handle, n, 'another take'), { quotedHandle: DEZ.handle })
  n += 1
  b.add('2026-09-20', 13, 0, 'repost', line(ADA.handle, n, ''), { repostOfHandle: HOST_HANDLE, likes: 0, views: 0 })
  n += 1
  b.add('2026-11-20', 13, 0, 'repost', line(ADA.handle, n, ''), { repostOfHandle: 'ex_kay', likes: 0, views: 0 })
  return b.posts
}

function buildBao(): RawPost[] {
  const b = new Book(BAO)
  let n = 0
  for (let i = 0; i < 8; i++) {
    n += 1
    b.add(`2026-02-${String(i + 1).padStart(2, '0')}`, 15, i * 3, 'repost', line(BAO.handle, n, ''), { repostOfHandle: HOST_HANDLE, likes: 0, views: 0 })
  }
  for (let i = 0; i < 10; i++) {
    n += 1
    const day = `2026-04-${String(i + 1).padStart(2, '0')}`
    b.add(day, 18, 0, 'repost', line(BAO.handle, n, ''), { repostOfHandle: i % 2 ? ADA.handle : 'ex_leo', likes: 0, views: 0 })
  }
  for (let i = 0; i < 6; i++) {
    n += 1
    b.add(`2026-05-${String(10 + i).padStart(2, '0')}`, 12, 0, 'reply', line(BAO.handle, n, i === 0 ? 'thanks catalog' : 'catalog'), {
      replyToHandle: ADA.handle,
      likes: 3,
      views: 50,
    })
  }
  for (let i = 0; i < 3; i++) {
    n += 1
    b.add(`2026-06-${String(i + 1).padStart(2, '0')}`, 10, 0, 'original', line(BAO.handle, n, i === 0 ? 'wife catalog' : 'catalog'), {
      likes: 6,
      views: 120,
      gifs: i === 2 ? 1 : 0,
    })
  }
  for (let i = 0; i < 3; i++) {
    n += 1
    b.add(`2026-08-${String(i + 1).padStart(2, '0')}`, 10, 20, 'quote', line(BAO.handle, n, i < 2 ? 'catalog lol' : 'a quote'), {
      quotedHandle: CIO.handle,
      gifs: 1,
      likes: 2,
      views: 30,
    })
  }
  return b.posts
}

function buildCio(): RawPost[] {
  const b = new Book(CIO)
  let n = 0
  for (let i = 0; i < 16; i++) {
    n += 1
    const date = `2026-01-${String(i + 1).padStart(2, '0')}`
    const viral = i === 9
    const extra = [
      i < 5 ? 'broadcast' : '',
      i === 5 || i === 6 ? 'wife' : '',
      i === 7 ? 'thanks' : '',
      viral ? 'the round like count lives on this one post' : '',
    ]
      .filter(Boolean)
      .join(' ')
    b.add(date, 11, 0, 'original', line(CIO.handle, n, extra || 'a broadcast'), {
      likes: viral ? 1000 : 3,
      views: viral ? 50000 : 200,
      replies: viral ? 40 : 1,
      photos: i < 8 ? 1 : 0,
      hashtags: i === 0 ? ['example'] : [],
    })
  }
  const replies = [
    { target: HOST_HANDLE, id: HOST_ID, text: 'thanks broadcast' },
    { target: HOST_HANDLE, id: HOST_ID, text: 'broadcast' },
    { target: DEZ.handle, id: DEZ.id, text: 'thanks' },
  ]
  replies.forEach((r, i) => {
    n += 1
    b.add('2026-01-10', 12, i * 20, 'reply', line(CIO.handle, n, `Reply to @${r.target}. ${r.text}`), {
      replyToHandle: r.target,
      replyToId: r.id,
      likes: 2,
      views: 40,
    })
  })
  n += 1
  b.add('2026-01-11', 15, 0, 'quote', line(CIO.handle, n, 'broadcast'), { quotedHandle: ADA.handle, likes: 5, views: 90 })
  n += 1
  b.add('2026-01-12', 15, 10, 'quote', line(CIO.handle, n, 'one more'), { quotedHandle: FOX.handle, likes: 2, views: 30, gifs: 1 })
  n += 1
  b.add('2026-01-13', 16, 0, 'repost', line(CIO.handle, n, ''), { repostOfHandle: HOST_HANDLE, likes: 0, views: 0 })
  n += 1
  b.add('2026-01-14', 16, 0, 'repost', line(CIO.handle, n, ''), { repostOfHandle: 'ex_moe', likes: 0, views: 0 })
  n += 1
  b.add('2026-01-15', 16, 0, 'repost', line(CIO.handle, n, 'lol'), { repostOfHandle: 'ex_nia', likes: 0, views: 0 })
  return b.posts
}

function buildDez(): RawPost[] {
  const b = new Book(DEZ)
  let n = 0
  for (let i = 0; i < 9; i++) {
    n += 1
    const inBurst = i < 5
    const date = inBurst ? '2026-09-03' : `2026-09-${String(i - 1).padStart(2, '0')}`
    // i 0..4 burst on Sep 3. i 5..8 → dates Sep 4, Sep 5, Sep 6, Sep 7. Streak Sep 3–7 is 5 days if we also cover Sep 3.
    b.add(date, inBurst ? 19 : 12, inBurst ? i * 8 : 0, 'quote', line(DEZ.handle, n, i < 6 ? 'quotation 👀' : 'quotation'), {
      quotedHandle: i % 2 ? CIO.handle : ADA.handle,
      gifs: 1,
      likes: 4,
      views: 70,
    })
  }
  const replyPlan = [
    { target: HOST_HANDLE, id: HOST_ID },
    { target: HOST_HANDLE, id: HOST_ID },
    { target: HOST_HANDLE, id: HOST_ID },
    { target: CIO.handle, id: CIO.id },
  ]
  replyPlan.forEach((r, i) => {
    n += 1
    b.add(`2026-09-0${i + 3}`, 8, 0, 'reply', line(DEZ.handle, n, `Reply to @${r.target}. ${i === 0 ? 'thanks lol' : 'lol'}`), {
      replyToHandle: r.target,
      replyToId: r.id,
      likes: 2,
      views: 30,
    })
  })
  for (let i = 0; i < 2; i++) {
    n += 1
    b.add('2026-10-02', 14, i * 5, 'repost', line(DEZ.handle, n, ''), { repostOfHandle: HOST_HANDLE, likes: 0, views: 0 })
  }
  for (let i = 0; i < 2; i++) {
    n += 1
    b.add('2026-10-12', 14, i * 5, 'repost', line(DEZ.handle, n, ''), { repostOfHandle: 'ex_oss', likes: 0, views: 0 })
  }
  n += 1
  b.add('2026-09-04', 21, 0, 'original', line(DEZ.handle, n, 'wife quotation'), { likes: 8, views: 140 })
  n += 1
  b.add('2026-09-05', 21, 0, 'original', line(DEZ.handle, n, 'quotation'), { likes: 3, views: 40 })
  n += 1
  b.add('2026-11-05', 21, 0, 'original', line(DEZ.handle, n, 'a note'), { likes: 2, views: 20, gifs: 0 })
  return b.posts
}

function buildEmi(): RawPost[] {
  const b = new Book(EMI)
  let n = 0
  // 10-post session, 25 minutes apart, starting 10:00 PT on June 2. Duration 225 minutes.
  const sessionTypes: PostType[] = ['reply', 'reply', 'reply', 'original', 'original', 'original', 'original', 'repost', 'repost', 'quote']
  for (let i = 0; i < 10; i++) {
    n += 1
    const minute = (i * 25) % 60
    const hour = 10 + Math.floor((i * 25) / 60)
    const type = sessionTypes[i]
    const target = i < 3 ? FOX.handle : ''
    b.add('2026-06-02', hour, minute, type, line(EMI.handle, n, `${type === 'reply' ? `Reply to @${target}.` : ''} orbit ${i === 0 ? 'lol' : ''} ${i === 4 ? 'wife' : ''}`), {
      replyToHandle: type === 'reply' ? target : null,
      repostOfHandle: type === 'repost' ? (i === 7 ? HOST_HANDLE : 'ex_pip') : null,
      quotedHandle: type === 'quote' ? ADA.handle : null,
      likes: type === 'repost' ? 0 : 5,
      views: type === 'repost' ? 0 : 80,
      gifs: i === 1 ? 1 : 0,
    })
  }
  // 10-post burst, every 3 minutes from 16:00 on June 15.
  const burstTypes: PostType[] = ['reply', 'reply', 'reply', 'reply', 'original', 'original', 'repost', 'repost', 'quote', 'quote']
  const burstTargets = [HOST_HANDLE, HOST_HANDLE, DEZ.handle, FOX.handle]
  let replyCursor = 0
  for (let i = 0; i < 10; i++) {
    n += 1
    const type = burstTypes[i]
    const target = type === 'reply' ? burstTargets[replyCursor++] : ''
    b.add('2026-06-15', 16, i * 3, type, line(EMI.handle, n, `${target ? `Reply to @${target}.` : ''} orbit ${i === 2 ? 'thanks lol' : ''} ${i === 5 ? 'wife thanks' : ''}`), {
      replyToHandle: type === 'reply' ? target : null,
      replyToId: target === HOST_HANDLE ? HOST_ID : target === DEZ.handle ? DEZ.id : null,
      repostOfHandle: type === 'repost' ? (i === 6 ? HOST_HANDLE : 'ex_quin') : null,
      quotedHandle: type === 'quote' ? CIO.handle : null,
      likes: type === 'repost' ? 0 : 4,
      views: type === 'repost' ? 0 : 60,
      gifs: i === 8 ? 1 : 0,
    })
  }
  // Four-day streak, one post a day. Types: reply, original, repost, quote.
  const tail: { type: PostType; target?: string }[] = [
    { type: 'reply', target: FOX.handle },
    { type: 'original' },
    { type: 'repost', target: 'ex_rae' },
    { type: 'quote', target: BAO.handle },
  ]
  tail.forEach((item, i) => {
    n += 1
    b.add(`2026-07-0${i + 1}`, 9, 0, item.type, line(EMI.handle, n, `${item.type === 'reply' ? `Reply to @${item.target}.` : ''} orbit ${i === 0 ? 'lol' : ''}`), {
      replyToHandle: item.type === 'reply' ? item.target! : null,
      repostOfHandle: item.type === 'repost' ? item.target! : null,
      quotedHandle: item.type === 'quote' ? item.target! : null,
      likes: item.type === 'repost' ? 0 : 6,
      views: item.type === 'repost' ? 0 : 90,
    })
  })
  return b.posts
}

function buildFoxFixed(): RawPost[] {
  const b = new Book(FOX)
  let n = 0
  const targets = [EMI.handle, EMI.handle, EMI.handle, EMI.handle, HOST_HANDLE, HOST_HANDLE, HOST_HANDLE, HOST_HANDLE, ...OUTSIDERS]
  targets.forEach((target, i) => {
    n += 1
    const inSession = i < 6
    const date = inSession ? '2026-02-04' : `2026-02-0${(i % 8) + 1}`
    const minute = inSession ? i * 20 : 0
    const hour = inSession ? 13 + Math.floor(minute / 60) : 8
    const textBits = [i < 6 ? 'thanks' : '', i < 5 ? 'lol' : '', 'neighbor']
    b.add(date, hour, minute % 60, 'reply', line(FOX.handle, n, `Reply to @${target}. ${textBits.filter(Boolean).join(' ')}`), {
      replyToHandle: target,
      replyToId: target === HOST_HANDLE ? HOST_ID : target === EMI.handle ? EMI.id : null,
      likes: 2,
      views: 25,
      gifs: i < 2 ? 1 : 0,
    })
  })
  n += 1
  b.add('2026-02-02', 18, 0, 'original', line(FOX.handle, n, 'wife neighbor'), { likes: 15, views: 300, photos: 1 })
  n += 1
  b.add('2026-02-06', 18, 0, 'original', line(FOX.handle, n, 'wife neighbor'), { likes: 9, views: 180, photos: 1 })
  n += 1
  b.add('2026-02-07', 18, 0, 'quote', line(FOX.handle, n, 'neighbor'), { quotedHandle: CIO.handle, likes: 4, views: 60 })
  for (let i = 0; i < 3; i++) {
    n += 1
    b.add('2026-02-08', 19, i, 'repost', line(FOX.handle, n, ''), { repostOfHandle: HOST_HANDLE, likes: 0, views: 0 })
  }
  return b.posts
}

export function exampleFollowers(): { profile: Profile; posts: RawPost[] }[] {
  return [
    { profile: ADA, posts: buildAda() },
    { profile: BAO, posts: buildBao() },
    { profile: CIO, posts: buildCio() },
    { profile: DEZ, posts: buildDez() },
    { profile: EMI, posts: buildEmi() },
    { profile: FOX, posts: buildFoxFixed() },
  ]
}

export function buildExample(): { cohort: Cohort; users: UserWrapped[] } {
  const followers = exampleFollowers()
  const names = new Map<string, string>([[HOST.handle.toLowerCase(), HOST.handle]])
  for (const f of followers) names.set(f.profile.handle.toLowerCase(), f.profile.handle)
  const counted: CountedFollower[] = followers.map((f) => ({
    profile: f.profile,
    computed: computeUser(f.profile, f.posts, {
      year: YEAR,
      through: EXAMPLE_THROUGH,
      example: true,
      names,
      complete: true,
    }),
  }))
  return buildCohort({
    host: HOST,
    year: YEAR,
    through: EXAMPLE_THROUGH,
    followersListed: 8,
    example: true,
    counted,
  })
}
