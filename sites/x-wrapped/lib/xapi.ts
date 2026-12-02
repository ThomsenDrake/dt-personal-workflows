import type { PostType, Profile, RawPost } from './types.ts'

export const API = 'https://api.x.com/2'

const USER_FIELDS = 'id,name,username,description,profile_image_url,profile_banner_url,protected,public_metrics,verified'
const TWEET_FIELDS = 'id,text,created_at,public_metrics,entities,attachments,referenced_tweets,in_reply_to_user_id,note_tweet,author_id'

export type ApiUser = {
  id: string
  name?: string
  username: string
  description?: string
  profile_image_url?: string
  profile_banner_url?: string
  protected?: boolean
  verified?: boolean
  public_metrics?: { followers_count?: number }
}

export type ApiTweet = {
  id: string
  text?: string
  created_at?: string
  author_id?: string
  public_metrics?: {
    retweet_count?: number
    reply_count?: number
    like_count?: number
    quote_count?: number
    bookmark_count?: number
    impression_count?: number
  }
  entities?: {
    hashtags?: { tag: string }[]
    mentions?: { username: string }[]
    urls?: { expanded_url?: string }[]
  }
  attachments?: { media_keys?: string[] }
  referenced_tweets?: { type: string; id: string }[]
  in_reply_to_user_id?: string
  note_tweet?: { text?: string }
}

export type ApiIncludes = {
  media?: { media_key: string; type: string }[]
  tweets?: { id: string; author_id?: string }[]
  users?: { id: string; username?: string }[]
}

export function userUrl(id: string): string {
  return `${API}/users/${encodeURIComponent(id)}?${new URLSearchParams({ 'user.fields': USER_FIELDS })}`
}

export function followersUrl(id: string, maxResults: number, paginationToken?: string | null): string {
  const q = new URLSearchParams({ max_results: String(maxResults), 'user.fields': USER_FIELDS })
  if (paginationToken) q.set('pagination_token', paginationToken)
  return `${API}/users/${encodeURIComponent(id)}/followers?${q}`
}

export function tweetsUrl(id: string, opts: { maxResults: number; start: string; end: string; paginationToken?: string | null }): string {
  const q = new URLSearchParams({
    max_results: String(opts.maxResults),
    start_time: opts.start,
    end_time: opts.end,
    'tweet.fields': TWEET_FIELDS,
    expansions: 'attachments.media_keys,referenced_tweets.id,referenced_tweets.id.author_id',
    'media.fields': 'type,media_key',
    'user.fields': 'id,username',
  })
  if (opts.paginationToken) q.set('pagination_token', opts.paginationToken)
  return `${API}/users/${encodeURIComponent(id)}/tweets?${q}`
}

export function mapUser(user: ApiUser): Profile {
  return {
    id: user.id,
    handle: user.username,
    name: user.name || user.username,
    avatar: (user.profile_image_url ?? '').replace('_normal.', '_400x400.'),
    banner: user.profile_banner_url ?? '',
    bio: user.description ?? '',
    verified: !!user.verified,
    followers: user.public_metrics?.followers_count ?? 0,
    protected: !!user.protected,
  }
}

function usernameFor(includes: ApiIncludes | undefined, tweetId: string | undefined): string | null {
  if (!tweetId || !includes) return null
  const tweet = includes.tweets?.find((t) => t.id === tweetId)
  if (!tweet?.author_id) return null
  return includes.users?.find((u) => u.id === tweet.author_id)?.username ?? null
}

/** Normalize one timeline tweet. Reposts, quotes, and replies are mutually exclusive, in that order. */
export function mapTweet(tweet: ApiTweet, includes?: ApiIncludes): RawPost | null {
  if (!tweet.id || !tweet.created_at) return null
  const refs = tweet.referenced_tweets ?? []
  const retweet = refs.find((r) => r.type === 'retweeted')
  const quoted = refs.find((r) => r.type === 'quoted')
  const replied = refs.find((r) => r.type === 'replied_to')
  let type: PostType
  if (retweet) type = 'repost'
  else if (quoted) type = 'quote'
  else if (replied || tweet.in_reply_to_user_id) type = 'reply'
  else type = 'original'

  const keys = new Set(tweet.attachments?.media_keys ?? [])
  let photos = 0
  let gifs = 0
  let videos = 0
  for (const media of includes?.media ?? []) {
    if (!keys.has(media.media_key)) continue
    if (media.type === 'photo') photos++
    else if (media.type === 'animated_gif') gifs++
    else if (media.type === 'video') videos++
  }

  const text = tweet.note_tweet?.text || tweet.text || ''
  let repostOfHandle = type === 'repost' ? usernameFor(includes, retweet?.id) : null
  if (type === 'repost' && !repostOfHandle) {
    const match = text.match(/^RT @([A-Za-z0-9_]{1,15})\b/)
    if (match) repostOfHandle = match[1]
  }
  const replyAuthor = replied ? includes?.tweets?.find((t) => t.id === replied.id)?.author_id : undefined
  return {
    id: tweet.id,
    text,
    createdAt: tweet.created_at,
    type,
    likes: tweet.public_metrics?.like_count ?? 0,
    views: tweet.public_metrics?.impression_count ?? 0,
    replies: tweet.public_metrics?.reply_count ?? 0,
    reposts: tweet.public_metrics?.retweet_count ?? 0,
    quotes: tweet.public_metrics?.quote_count ?? 0,
    bookmarks: tweet.public_metrics?.bookmark_count ?? 0,
    photos,
    gifs,
    videos,
    link: (tweet.entities?.urls?.length ?? 0) > 0,
    replyToId: type === 'reply' ? tweet.in_reply_to_user_id || replyAuthor || null : null,
    replyToHandle: type === 'reply' ? usernameFor(includes, replied?.id) : null,
    quotedHandle: type === 'quote' ? usernameFor(includes, quoted?.id) : null,
    repostOfHandle,
    mentions: (tweet.entities?.mentions ?? []).map((m) => m.username).filter(Boolean),
    hashtags: (tweet.entities?.hashtags ?? []).map((h) => h.tag).filter(Boolean),
  }
}

/** Fill a missing reply handle when the id is the host or the author. */
export function resolveKnownHandles(post: RawPost, ids: Map<string, string>): RawPost {
  if (post.replyToId && !post.replyToHandle) post.replyToHandle = ids.get(post.replyToId) ?? null
  return post
}
