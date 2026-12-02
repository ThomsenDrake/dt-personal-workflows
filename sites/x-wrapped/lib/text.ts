const STOP = new Set(
  `a an the and or but if in on of to for from with at by as is it its this that these those be was were been are am
i you we they he she them me my your our their not no nor so than then too very can will just about into over after
before out up down what which who whom when where why how all any each few more most other some such only own same
also now don example data post posts reply replies quote quotes repost reposts https http www com rt
lol lmao haha`.split(/\s+/),
)

const EMOJI = /\p{Extended_Pictographic}(?:\uFE0F|\uFE0E)?(?:\p{Emoji_Modifier})?(?:\u200D\p{Extended_Pictographic}(?:\uFE0F|\uFE0E)?(?:\p{Emoji_Modifier})?)*/gu

export function isLaugh(text: string): boolean {
  return /(?:^|[^a-z0-9_])(?:lol|lmao|haha)(?:[^a-z0-9_]|$)|😂/i.test(text)
}

/** Occurrences of "thanks" or "thank you". */
export function countThanks(text: string): number {
  return (text.match(/\bthanks\b/gi)?.length ?? 0) + (text.match(/\bthank you\b/gi)?.length ?? 0)
}

export function mentionsWife(text: string): boolean {
  return /\bwife(?:'s|s)?\b/i.test(text)
}

export function isCaps(text: string): boolean {
  const letters = text.match(/\p{L}/gu) ?? []
  if (letters.length < 8) return false
  const upper = letters.filter((ch) => ch === ch.toUpperCase() && ch !== ch.toLowerCase()).length
  return upper / letters.length >= 0.8
}

export function wordCount(text: string): number {
  return text.trim().split(/\s+/).filter(Boolean).length
}

export function tokens(text: string): string[] {
  return (text.toLowerCase().match(/[a-z][a-z']{2,}/g) ?? [])
    .map((w) => w.replace(/^'+|'+$/g, ''))
    .filter((w) => w.length >= 3 && !STOP.has(w))
}

export function emojisIn(text: string): string[] {
  return text.match(EMOJI) ?? []
}

export function bump(map: Map<string, number>, key: string, n = 1) {
  if (!key) return
  map.set(key, (map.get(key) ?? 0) + n)
}

export function topPairs(map: Map<string, number>, n: number): { key: string; count: number }[] {
  return [...map.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .slice(0, n)
    .map(([key, count]) => ({ key, count }))
}
