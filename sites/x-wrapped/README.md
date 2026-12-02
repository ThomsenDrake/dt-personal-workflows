# X Wrapped ’26 for @ThomsenDrake

A 2026 wrapped for the **followers** of [@ThomsenDrake](https://x.com/ThomsenDrake) (user id `796393355974443008`). The account is the index. Each counted follower gets a year of their own: a reel at `/{handle}` and a deep dive at `/{handle}?alt=true`. The homepage ranks that crowd.

Days are Pacific time (`America/Los_Angeles`). A post is an original, a reply, a quote, or a repost. Likes and views are summed on posts the person wrote. Reposts still count as posts, and they decide the Curator type, but they are left out of likes, views, and words.

This is an independent recreation of the idea behind [x-wrapped.timo.gg](https://x-wrapped.timo.gg/). The stats and the two page types match that concept. The assets are original.

## Run it

```bash
npm install
npm run example   # writes labeled sample files to data/sample/
npm run dev       # http://127.0.0.1:4179
```

`npm run dev` serves `data/_cohort.js` and `data/{handle}.js`. Those paths are the real count once `npm run publish` has run. Until then the dev server has no cohort. The sample is kept beside it and is not what the site loads.

```bash
npm test
npm run build
```

## Real data and the sample

| Path | What it is |
| --- | --- |
| `data/_cohort.js` | `window.WRAPPED_COHORT`. Homepage. Real followers only. |
| `data/{handle}.js` | `window.WRAPPED_DATA`. One counted follower. |
| `data/manifest.json` | Names, personas, and post counts for Open Graph tags. |
| `data/sample/` | EXAMPLE DATA. Six fictional followers. Not loaded by the site. |
| `data/cache/` | Local only, and gitignored. The follower list, normalized timelines, and progress file. This repository is public, so the raw checkpoint stays off GitHub. `npm run publish` rebuilds the files above from that cache. |

Nothing in `data/sample/` is a measurement. Bios there start with `EXAMPLE DATA`.

## How a follower is typed

Shares are integer percents of originals, replies, quotes, and reposts, rounded so they sum to 100.

- **The Commentator** — quotes are at least 25% and not clearly behind the other three.
- **The Curator** — reposts are at least half.
- **The Reply Guy** — replies are at least 60%.
- **The Broadcaster** — originals are at least half and the largest slice.
- **The All-Rounder** — nothing clears those lines.

Other definitions, same as the reference page:

- Laughs: a post matching `lol`, `lmao`, `haha`, or 😂.
- Thanks: occurrences of “thanks” or “thank you”.
- Wife: posts that mention “wife”.
- Streak: consecutive Pacific days with at least one post.
- Session: a run of posts with no gap longer than 30 minutes. The board value is the length in minutes.
- Fastest hour: the most posts inside any 60-minute window.
- Signature word: a word of 4+ letters used at least 4 times, by at most a quarter of this set, with lift at least 2 against everyone else here.
- Novels: words typed ÷ 90,000.

## Fetch more

The live pull for this repo uses the signed-in X connection, read-only: profile, follower pages, and each follower’s timeline. It does not post, follow, like, or block.

```bash
npm run publish
```

That rebuilds `data/_cohort.js` and the per-follower files from `data/cache/norm/`. Followers with a finished timeline and at least one 2026 post are counted. Protected accounts and accounts whose profile shows zero posts are listed and not counted.

`scripts/fetch.ts` is the same pipeline against the X API v2 with `X_BEARER_TOKEN`, for a machine that is not signed into the X plugin. It paginates followers, backs off on 429 using `x-rate-limit-reset`, and resumes from `data/checkpoint.json` (gitignored, because that file holds raw posts).

```bash
X_BEARER_TOKEN=... npm run fetch -- --limit 25
X_BEARER_TOKEN=... npm run fetch -- --limit 0   # rewrite files from the checkpoint, no new calls
```

`--limit` is how many additional public timelines to finish this run. The default host is `796393355974443008` and the default year is 2026.

### Call cost

Shared, once:

- 1 `GET /2/users/:id` for the host.
- `ceil(followers / 1000)` follower pages. This account is 1,786 followers, which is 2 pages. The client asks for 1,000 and falls back to 100 if the token rejects that.

Per follower who is not protected and whose profile is not already empty:

- `ceil(posts / 100)` calls to `GET /2/users/:id/tweets`, and at least 1.
- The timeline endpoint returns at most the latest 3,200 posts (32 pages). A heavier year is marked `complete: false`.
- Paging stops once a page’s oldest post is before 2026, so a quiet year is often one call.

App-only limits commonly published for these routes are on the order of 300 follower requests and 10,000 timeline requests per 15 minutes. A user token is tighter (often a few hundred timeline requests per 15 minutes). The script sleeps until `x-rate-limit-reset` instead of trusting a table. Each post object also counts toward the monthly post cap on most access tiers.

## Deploy

GitHub Actions deploys this directory from the monorepo. The workflow is [`.github/workflows/deploy-x-wrapped.yml`](../../.github/workflows/deploy-x-wrapped.yml). A pull request that touches `sites/x-wrapped` runs the tests and the production build. A push to `main`, or a manual run of **Deploy X Wrapped**, publishes the Worker.

The deploy job reads two repository secrets, separate from the Morning Star review secrets:

- `CLOUDFLARE_API_TOKEN`. Create it from the **Edit Cloudflare Workers** template. The first deploy that attaches the hostname also needs **Zone → Workers Routes → Write** on `draket.xyz`.
- `CLOUDFLARE_ACCOUNT_ID`. The account that should own the Worker. See [Find account and zone IDs](https://developers.cloudflare.com/fundamentals/account/find-account-and-zone-ids/).

`wrangler.jsonc` names the Worker `x-wrapped-drake`, serves `./dist`, and attaches `wrapped.draket.xyz` as a custom domain. That zone has to already be on the same Cloudflare account. Unknown paths serve `index.html`. A small worker rewrites the title and Open Graph tags from `data/manifest.json`, including `/{handle}?alt=true`.

```bash
npm test
npm run build
npm run deploy
```

Share cards are the `?view=share` layouts (home, reel, and deep dive), 1200×630 when the window is that size. Generate PNGs after a real publish with:

```bash
npm run og
```

## Schema

`window.WRAPPED_COHORT` (`data/_cohort.js`):

- `example`, `host`, `hostId`, `hostName`, `year`, `tz`, `through`
- `followersListed`, `counted`
- `totals`: `posts`, `replies`, `likes`, `views`, `words`, `gifs`, `photos`, `laughs`, `thanks`, `caps`
- `busiestDay`: `{ date, posts }`
- `personas`: `{ title, count }[]`
- `words`, `emojis`, `repliedToMost` (`handle`, `replies`, `from`)
- `boards`: `hostReplies`, `posts`, `streak`, `topPost`, `circle`, `burst`, `session`, `views`, `likes`, `hostReposts`, `laughs`, `thanks`, `wife`, `gifs`. Each row is `{ handle, name, avatar, value, note?, text?, url? }`. The page shows five.
- `pairs`: `{ a, b, ab, ba }`
- `signatureWords`: `{ handle, word }[]`
- `people`: `{ handle, name, avatar, persona, posts }[]` for search

`window.WRAPPED_DATA` (`data/{handle}.js`): profile fields, `totals` (the four post kinds, authored, likes, views, replies and reposts received, bookmarks, words, media, active days, median and average likes, laughs, thanks, wife, self replies, circle), `mix` percents, `persona`, `badges`, `findings`, `chronotype`, `months`, `days` (`[date, count]` from Jan 1 through `through`), `heatmap` (Sunday-first, 24 Pacific hours), `hours`, `weekdays`, streak, gap, burst, session, `topPosts`, `people` (replied to, mentioned, quoted, reposted), `words`, `emojis`, `hashtags`, `complete`.
