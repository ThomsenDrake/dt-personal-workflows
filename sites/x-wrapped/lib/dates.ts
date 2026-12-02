import { TZ } from './constants.ts'

const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']

export function zonedParts(iso: string): { date: string; hour: number; minute: number } {
  const fmt = new Intl.DateTimeFormat('en-US', {
    timeZone: TZ,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  })
  const g = Object.fromEntries(
    fmt.formatToParts(new Date(iso)).filter((p) => p.type !== 'literal').map((p) => [p.type, p.value]),
  )
  let hour = Number(g.hour)
  if (hour === 24) hour = 0
  return { date: `${g.year}-${g.month}-${g.day}`, hour, minute: Number(g.minute) }
}

export function utcParts(iso: string): { hour: number; weekday: number } {
  const d = new Date(iso)
  return { hour: d.getUTCHours(), weekday: d.getUTCDay() }
}

/** Weekday of a calendar date. 0 is Sunday. */
export function weekdayIndex(date: string): number {
  const [y, m, d] = date.split('-').map(Number)
  return new Date(Date.UTC(y, m - 1, d)).getUTCDay()
}

export function weekdayName(date: string): string {
  return WEEKDAYS[weekdayIndex(date)]
}

export function addDays(date: string, n: number): string {
  const [y, m, d] = date.split('-').map(Number)
  return new Date(Date.UTC(y, m - 1, d + n)).toISOString().slice(0, 10)
}

export function eachDate(start: string, end: string): string[] {
  if (start > end) return []
  const out: string[] = []
  for (let d = start; d <= end && out.length < 400; d = addDays(d, 1)) out.push(d)
  return out
}

export function daysBetween(a: string, b: string): number {
  const [ay, am, ad] = a.split('-').map(Number)
  const [by, bm, bd] = b.split('-').map(Number)
  return Math.round((Date.UTC(by, bm - 1, bd) - Date.UTC(ay, am - 1, ad)) / 86400000)
}

/**
 * UTC instant for a Pacific wall-clock time.
 * The offset is checked against Intl, so PST and PDT both land on the right hour.
 */
export function pacificToUtc(date: string, hour: number, minute = 0): string {
  const [y, m, d] = date.split('-').map(Number)
  let guess = Date.UTC(y, m - 1, d, hour + 8, minute)
  const want = Date.UTC(y, m - 1, d, hour, minute)
  const got = zonedParts(new Date(guess).toISOString())
  const [gy, gm, gd] = got.date.split('-').map(Number)
  const have = Date.UTC(gy, gm - 1, gd, got.hour, got.minute)
  guess += want - have
  return new Date(guess).toISOString()
}

export function hourLabel(h: number): string {
  const hr = h % 12 === 0 ? 12 : h % 12
  return `${hr}${h < 12 ? 'am' : 'pm'}`
}

export function shortDate(date: string): string {
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
  const [, m, d] = date.split('-').map(Number)
  return `${months[m - 1]} ${d}`
}

export function monthLabel(month: number): string {
  return ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][month - 1]
}

export function todayPacific(now = new Date()): string {
  return zonedParts(now.toISOString()).date
}
