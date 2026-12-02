interface Env {
  ASSETS: { fetch(input: Request | URL | string): Promise<Response> }
}

type Manifest = {
  example: boolean
  host: string
  year: number
  counted: number
  followersListed: number
  posts: number
  views: number
  handles: Record<string, { name: string; persona: string; posts: number; example?: boolean }>
}

function big(n: number): string {
  if (n >= 1e9) return `${(n / 1e9).toFixed(1).replace(/\.0$/, '')}B`
  if (n >= 1e6) return `${(n / 1e6).toFixed(n >= 1e8 ? 0 : 1).replace(/\.0$/, '')}M`
  if (n >= 1e4) return `${Math.round(n / 1e3)}K`
  return Math.round(n).toLocaleString('en-US')
}

function escapeAttr(value: string): string {
  return value.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;')
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url)
    if (request.method !== 'GET' && request.method !== 'HEAD') return env.ASSETS.fetch(request)
    const indexRes = await env.ASSETS.fetch(new Request(new URL('/index.html', url.origin)))
    if (!indexRes.ok) return indexRes
    const manifest = await loadManifest(env, url.origin)
    const html = applyMeta(await indexRes.text(), metaFor(url, manifest))
    return new Response(request.method === 'HEAD' ? null : html, {
      status: 200,
      headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'public, max-age=60' },
    })
  },
}

async function loadManifest(env: Env, origin: string): Promise<Manifest | null> {
  const res = await env.ASSETS.fetch(new URL('/data/manifest.json', origin).toString())
  if (!res.ok) return null
  return (await res.json()) as Manifest
}

function metaFor(url: URL, manifest: Manifest | null): { title: string; description: string; image: string; page: string } {
  const origin = url.origin
  const path = decodeURIComponent(url.pathname).replace(/\/+$/, '') || '/'
  const alt = url.searchParams.get('alt') === 'true'
  const fallback = {
    title: "Wrapped ’26: @ThomsenDrake’s followers, counted",
    description: 'A 2026 wrapped for the people who follow @ThomsenDrake.',
    image: `${origin}/share/home.png`,
    page: `${origin}/`,
  }
  if (!manifest) return { ...fallback, page: `${origin}${url.pathname}${url.search}` }
  const yy = String(manifest.year).slice(2)
  if (path === '/' || path === '/index.html') {
    const example = manifest.example ? 'EXAMPLE DATA. ' : ''
    return {
      title: `Wrapped ’${yy}: @${manifest.host}’s followers, counted`,
      description: `${example}${manifest.counted.toLocaleString('en-US')} followers, ${big(manifest.posts)} posts. Find your year on X.`,
      image: `${origin}/share/home.png`,
      page: `${origin}/`,
    }
  }
  const handle = path.slice(1)
  const entry = manifest.handles[handle.toLowerCase()]
  if (!entry || !/^[\w]{1,20}$/.test(handle)) {
    return {
      title: `Wrapped ’${yy}`,
      description: `@${handle} isn’t counted yet. ${manifest.counted.toLocaleString('en-US')} of @${manifest.host}’s followers are done so far.`,
      image: `${origin}/share/home.png`,
      page: `${origin}/${handle}`,
    }
  }
  const kind = alt ? 'bento' : 'story'
  return {
    title: `${entry.name}'s ${manifest.year} on X`,
    description: `${entry.posts.toLocaleString('en-US')} posts in ${manifest.year}. ${entry.persona}.`,
    image: `${origin}/share/${kind}/${handle.toLowerCase()}.png`,
    page: `${origin}/${entry.name ? handle : handle}${alt ? '?alt=true' : ''}`,
  }
}

function applyMeta(html: string, meta: { title: string; description: string; image: string; page: string }): string {
  let out = html.replace(/<title>[\s\S]*?<\/title>/, `<title>${escapeAttr(meta.title)}</title>`)
  const set = (attr: 'name' | 'property', key: string, value: string) => {
    const re = new RegExp(`(<meta\\s+${attr}="${key}"\\s+content=")[^"]*(")`, 'i')
    if (re.test(out)) out = out.replace(re, `$1${escapeAttr(value)}$2`)
  }
  set('name', 'description', meta.description)
  set('property', 'og:title', meta.title)
  set('property', 'og:description', meta.description)
  set('property', 'og:url', meta.page)
  set('property', 'og:image', meta.image)
  set('name', 'twitter:title', meta.title)
  set('name', 'twitter:description', meta.description)
  set('name', 'twitter:image', meta.image)
  return out
}
