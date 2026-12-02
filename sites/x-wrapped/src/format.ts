export function esc(value: unknown): string {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c] ?? c)
}

export function num(n: number): string {
  return Math.round(n || 0).toLocaleString('en-US')
}

export function big(n: number): string {
  const v = n || 0
  if (v >= 1e9) return `${(v / 1e9).toFixed(1).replace(/\.0$/, '')}B`
  if (v >= 1e6) return `${(v / 1e6).toFixed(v >= 1e8 ? 0 : 1).replace(/\.0$/, '')}M`
  if (v >= 1e4) return `${Math.round(v / 1e3)}K`
  return num(v)
}

export function pl(n: number, one: string, many?: string): string {
  return `${num(n)} ${n === 1 ? one : many || `${one}s`}`
}

export function hrs(minutes: number): string {
  const h = Math.floor(minutes / 60)
  const m = minutes % 60
  return `${h}h ${String(m).padStart(2, '0')}m`
}

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']

export function shortDate(date: string): string {
  return `${MONTHS[Number(date.slice(5, 7)) - 1]?.slice(0, 3) ?? ''} ${Number(date.slice(8))}`
}

export function longDate(date: string): string {
  const [y, m, d] = date.split('-').map(Number)
  const dow = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'][new Date(Date.UTC(y, m - 1, d)).getUTCDay()]
  return `${dow}, ${MONTHS[m - 1]} ${d}`
}

export function av(p: { name?: string; handle: string; avatar?: string }): string {
  const letter = [...(p.name || p.handle).trim()][0] || '?'
  const img = p.avatar
    ? `<img alt="" src="${esc(p.avatar)}" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">`
    : ''
  return `<span class="av">${esc(letter.toUpperCase())}${img}</span>`
}

export function siteName(): string {
  const given = new URLSearchParams(location.search).get('site') || ''
  if (/^[a-z0-9.-]+$/i.test(given)) return given
  return location.host || 'wrapped.draket.xyz'
}

export function pageUrl(path: string): string {
  return `${location.origin}${path}`
}

export function intent(text: string, url: string): string {
  return `https://x.com/intent/post?text=${encodeURIComponent(text)}&url=${encodeURIComponent(url)}`
}

export const app = () => document.querySelector('#app') as HTMLElement
export const card = () => document.querySelector('#card') as HTMLElement
