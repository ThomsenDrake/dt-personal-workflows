/** The account whose followers are indexed. The wrapped belongs to those followers. */
export const HOST_ID = '796393355974443008'
export const HOST_HANDLE = 'ThomsenDrake'
export const YEAR = 2026
export const TZ = 'America/Los_Angeles'
export const SITE_ORIGIN = 'https://wrapped.draket.xyz'
export const NOVEL_WORDS = 90_000
export const SESSION_GAP_MS = 30 * 60 * 1000
export const BURST_WINDOW_MS = 60 * 60 * 1000

/** App-only ceilings the client asks for. Tweet pages are 100; follower pages try 1,000 and fall back to 100. */
export const TWEET_PAGE = 100
export const FOLLOWER_PAGE = 1000
export const FOLLOWER_PAGE_FALLBACK = 100
/** GET /2/users/:id/tweets returns at most the latest 3,200 posts. */
export const TWEET_CAP = 3200
