import type { Persona } from './types.ts'

/** Largest-remainder rounding so the four shares are integers and sum to 100. */
export function percentShares(counts: number[], total: number): number[] {
  if (!total) return counts.map(() => 0)
  const raw = counts.map((c) => (c / total) * 100)
  const flo = raw.map((v) => Math.floor(v))
  let left = 100 - flo.reduce((a, b) => a + b, 0)
  const order = raw
    .map((v, i) => [v - flo[i], i] as const)
    .sort((a, b) => b[0] - a[0] || a[1] - b[1])
  for (let k = 0; k < left; k++) flo[order[k][1]]++
  return flo
}

/**
 * Five types, from the post mix. Cutoffs were checked against mixes published on
 * x-wrapped.timo.gg (a reply-heavy year, a repost-heavy year, a quote-heavy year
 * that is not quite the largest slice, an original-heavy year, and a split year).
 * Shares are the rounded percents above.
 *
 * Commentator: quotes are at least 25% and not clearly behind replies, originals, or reposts.
 * Curator: reposts are at least half.
 * Reply Guy: replies are at least 60%.
 * Broadcaster: originals are at least half and the largest slice.
 * All-Rounder: nothing above those lines.
 */
export function classify(originals: number, replies: number, quotes: number, retweets: number): Persona {
  const posts = originals + replies + quotes + retweets
  if (!posts) {
    return { id: 'quiet', title: 'The Quiet Year', blurb: 'No public posts in 2026.' }
  }
  const [o, r, q, rt] = percentShares([originals, replies, quotes, retweets], posts)
  if (q >= 25 && q >= r - 2 && q >= o && q + 2 >= rt) {
    return {
      id: 'commentator',
      title: 'The Commentator',
      blurb: `${q}% of your posts were quote posts. You always have a take.`,
    }
  }
  if (rt >= 50) {
    return {
      id: 'curator',
      title: 'The Curator',
      blurb: `${rt}% of your posts were reposts. Your timeline is a hand-picked feed.`,
    }
  }
  if (r >= 60) {
    return {
      id: 'reply',
      title: 'The Reply Guy',
      blurb: `${r}% of your posts were replies. You live in other people's threads.`,
    }
  }
  if (o >= 50 && o >= r && o >= rt && o >= q) {
    return {
      id: 'broadcaster',
      title: 'The Broadcaster',
      blurb: `${o}% of your posts were originals. You start the conversations.`,
    }
  }
  return {
    id: 'allrounder',
    title: 'The All-Rounder',
    blurb: 'Posts, replies, quotes and reposts in near-equal measure.',
  }
}
