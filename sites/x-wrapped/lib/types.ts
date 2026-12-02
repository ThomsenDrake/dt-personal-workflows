export type PostType = 'original' | 'reply' | 'quote' | 'repost'

export type Profile = {
  id: string
  handle: string
  name: string
  avatar: string
  banner: string
  bio: string
  verified: boolean
  followers: number
  protected: boolean
}

/** One post after it has been normalized out of the X API payload. */
export type RawPost = {
  id: string
  text: string
  createdAt: string
  type: PostType
  likes: number
  views: number
  replies: number
  reposts: number
  quotes: number
  bookmarks: number
  photos: number
  gifs: number
  videos: number
  link: boolean
  replyToId: string | null
  replyToHandle: string | null
  quotedHandle: string | null
  repostOfHandle: string | null
  mentions: string[]
  hashtags: string[]
}

export type Persona = {
  id: 'reply' | 'curator' | 'broadcaster' | 'commentator' | 'allrounder' | 'quiet'
  title: string
  blurb: string
}

export type Badge = { id: string; title: string; blurb: string; score: number }

export type Finding = {
  id: string
  cat: string
  kicker: string
  big: string
  line: string
  rank: number
  of: number
  score: number
}

export type PostRef = {
  id: string
  url: string | null
  text: string
  date: string
  type: PostType
  likes: number
  views: number
  replies: number
  retweets: number
  quotes: number
  bookmarks: number
  replyTo: string | null
  quoted: string | null
}

export type MonthStat = {
  month: string
  label: string
  posts: number
  originals: number
  replies: number
  quotes: number
  retweets: number
  likes: number
  views: number
  topPost: PostRef | null
}

export type HandleCount = { handle: string; count: number }

export type UserWrapped = {
  example: boolean
  handle: string
  name: string
  avatar: string
  banner: string
  bio: string
  verified: boolean
  followers: number
  year: number
  tz: string
  /** Last Pacific day included in the day grid. */
  through: string
  range: { first: string; last: string }
  totals: {
    posts: number
    originals: number
    replies: number
    quotes: number
    retweets: number
    authored: number
    likes: number
    views: number
    repliesReceived: number
    retweetsReceived: number
    quotesReceived: number
    bookmarks: number
    words: number
    chars: number
    mediaPosts: number
    photos: number
    photoPosts: number
    gifs: number
    videos: number
    linkPosts: number
    activeDays: number
    medianLikes: number
    avgLikes: number
    laughs: number
    thanks: number
    wife: number
    caps: number
    selfReplies: number
    circle: number
  }
  mix: { replies: number; retweets: number; quotes: number; originals: number }
  persona: Persona
  badges: Badge[]
  findings: Finding[]
  complete: boolean
  chronotype: { id: 'day' | 'morning' | 'night'; title: string; share: number; blurb: string }
  months: MonthStat[]
  /** [pacific date, posts] from Jan 1 through `through`, zeros included. */
  days: [string, number][]
  /** Sunday-first, 24 hours, Pacific. */
  heatmap: number[][]
  heatmapUtc: number[][]
  hours: number[]
  weekdays: number[]
  busiestDay: { date: string; count: number } | null
  busiestHour: { hour: number; label: string; count: number } | null
  busiestWeekday: { day: string; count: number } | null
  bestMonth: string | null
  streak: { days: number; start: string; end: string } | null
  longestGap: { days: number; start: string; end: string } | null
  burst: { count: number; date: string }
  session: { minutes: number; posts: number; date: string } | null
  topPosts: { byLikes: PostRef[]; byViews: PostRef[]; byReplies: PostRef[]; byBookmarks: PostRef[] }
  firstPost: PostRef | null
  longestPost: PostRef | null
  people: { repliedTo: HandleCount[]; mentioned: HandleCount[]; quoted: HandleCount[]; retweeted: HandleCount[] }
  words: { word: string; count: number }[]
  emojis: { emoji: string; count: number }[]
  hashtags: { tag: string; count: number }[]
  averages: { postsPerActiveDay: number; charsPerPost: number; viewsPerPost: number }
  /** Replies this follower's originals and quotes received. Used for the conversation finding. */
  started: { posts: number; replies: number }
}

export type PersonRef = { handle: string; name: string; avatar: string }

export type BoardRow = PersonRef & {
  value: number
  note?: string
  text?: string
  url?: string | null
}

export type Pair = { a: PersonRef; b: PersonRef; ab: number; ba: number }

export type Cohort = {
  example: boolean
  host: string
  hostId: string
  hostName: string
  year: number
  tz: string
  through: string
  followersListed: number
  counted: number
  totals: {
    posts: number
    replies: number
    likes: number
    views: number
    words: number
    gifs: number
    photos: number
    laughs: number
    thanks: number
    caps: number
  }
  busiestDay: { date: string; posts: number } | null
  personas: { title: string; count: number }[]
  words: { word: string; count: number }[]
  emojis: { emoji: string; count: number }[]
  repliedToMost: { handle: string; replies: number; from: number }[]
  boards: {
    hostReplies: BoardRow[]
    hostReposts: BoardRow[]
    posts: BoardRow[]
    streak: BoardRow[]
    topPost: BoardRow[]
    views: BoardRow[]
    likes: BoardRow[]
    circle: BoardRow[]
    burst: BoardRow[]
    session: BoardRow[]
    gifs: BoardRow[]
    laughs: BoardRow[]
    thanks: BoardRow[]
    wife: BoardRow[]
  }
  pairs: Pair[]
  signatureWords: { handle: string; word: string }[]
  people: { handle: string; name: string; avatar: string; persona: string; posts: number }[]
}

export type ManifestEntry = { name: string; persona: string; posts: number; example: boolean }

export type Manifest = {
  example: boolean
  host: string
  hostName: string
  year: number
  counted: number
  followersListed: number
  posts: number
  views: number
  handles: Record<string, ManifestEntry>
}
