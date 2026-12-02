import type { BoardRow, Cohort } from '../lib/types.ts'
import { NOVEL_WORDS } from '../lib/constants.ts'
import { app, av, big, card, esc, num, pl, shortDate, siteName } from './format.ts'

const ORDER: { key: keyof Cohort['boards']; tone: string; title: (host: string) => string; cap: (host: string) => string; fmt: (n: number) => string; sub?: boolean; wide?: boolean }[] = [
  { key: 'hostReplies', tone: 'acid', title: (h) => `In @${h}’s replies`, cap: (h) => `Replies sent to @${h} this year.`, fmt: num },
  { key: 'posts', tone: 'cobalt', title: () => 'Posted the most', cap: () => 'Every post, reply, quote and repost.', fmt: num, sub: true },
  { key: 'streak', tone: 'flame', title: () => 'Longest streak', cap: () => 'Days in a row without missing one.', fmt: (n) => pl(n, 'day') },
  { key: 'topPost', tone: 'paper', title: () => 'Biggest post', cap: () => 'Most likes on a single post.', fmt: big, sub: true, wide: true },
  { key: 'circle', tone: 'forest', title: () => 'Widest circle', cap: () => 'Different people replied to.', fmt: num },
  { key: 'burst', tone: 'pink', title: () => 'Fastest hour', cap: () => 'Most posts inside 60 minutes.', fmt: num, sub: true },
  { key: 'session', tone: 'ink', title: () => 'Longest session', cap: () => 'Posting without a break longer than 30 minutes.', fmt: (n) => `${Math.floor(n / 60)}h ${String(n % 60).padStart(2, '0')}m`, sub: true, wide: true },
  { key: 'views', tone: 'acid', title: () => 'Most seen', cap: () => 'Views across the year.', fmt: big },
  { key: 'likes', tone: 'paper', title: () => 'Most total likes', cap: () => 'Likes on everything they posted this year.', fmt: big },
  { key: 'hostReposts', tone: 'cobalt', title: (h) => `@${h}’s amplifiers`, cap: (h) => `Reposts of @${h}.`, fmt: num },
  { key: 'laughs', tone: 'pink', title: () => 'Easily amused', cap: () => 'Posts with a lol, lmao, haha or 😂.', fmt: num },
  { key: 'thanks', tone: 'forest', title: () => 'Good manners', cap: () => 'Times they said thanks.', fmt: num },
  { key: 'wife', tone: 'pink', title: () => 'Biggest wife guy', cap: () => 'Posts that mention “wife”.', fmt: num },
  { key: 'gifs', tone: 'flame', title: () => 'GIF dealers', cap: () => 'GIFs posted.', fmt: num },
]

function row(r: BoardRow, i: number, fmt: (n: number) => string, sub: boolean, text: boolean): string {
  const note = text ? r.text : sub ? r.note : ''
  return `<a class="row" href="/${esc(r.handle)}"><i>${i + 1}</i>${av(r)}<span class="h">@${esc(r.handle)}${note ? `<small>${esc(note)}</small>` : ''}</span><b>${fmt(r.value)}</b></a>`
}

function boards(c: Cohort): string {
  const made = ORDER.map((b) => {
    const list = c.boards[b.key]
    if (!list || list.length < 3) return ''
    const wide = b.wide ? ' wide' : ''
    return `<section class="board${wide}" data-f="${b.tone}"><h3>${esc(b.title(c.host))}</h3><p class="cap">${esc(b.cap(c.host))}</p>${list.slice(0, 5).map((r, i) => row(r, i, b.fmt, !!b.sub, b.key === 'topPost')).join('')}</section>`
  }).filter(Boolean)
  // Fill the 3-column grid: if the spanned cells leave a hole, widen the last board.
  let span = 0
  const flags = made.map((html) => {
    const wide = html.includes(' wide')
    span += wide ? 2 : 1
    return wide
  })
  if (span % 3 !== 0 && made.length) {
    const last = made.length - 1
    if (!flags[last]) made[last] = made[last].replace('class="board"', 'class="board wide"')
  }
  return made.join('')
}

export function renderMissing(c: Cohort, handle: string) {
  document.title = `Wrapped ’${String(c.year).slice(2)}`
  app().innerHTML = `<div class="wrap"><header class="top"><div class="bar mono"><a href="/">Wrapped ’${String(c.year).slice(2)}</a><span>@${esc(c.host)}’s followers</span></div>
    <div class="res on" data-f="flame"><p>@${esc(handle)} isn’t counted yet.</p><p>${num(c.counted)} of @${esc(c.host)}’s ${num(c.followersListed)} followers are done so far. More are added as the count goes on.</p></div>
    <p class="lede"><a href="/">Back to the rankings</a></p></header></div>`
}

export function renderHomeShare(c: Cohort) {
  document.title = `Wrapped ’${String(c.year).slice(2)}: @${c.host}’s followers, counted`
  const t = c.totals
  card().hidden = false
  card().innerHTML = `<div class="sharecard" data-f="ink">
    <div class="top2"><span>@${esc(c.host)}’s followers, wrapped ’${String(c.year).slice(2)}</span><span>${esc(siteName())}</span></div>
    <h1>Your year on X, <em>counted.</em></h1>
    <div class="row3">
      <div data-f="cobalt"><b>${num(c.counted)}</b><span>followers counted so far</span></div>
      <div data-f="acid"><b>${big(t.posts)}</b><span>posts between you</span></div>
      <div data-f="flame"><b>${big(t.views)}</b><span>views on what you wrote</span></div>
    </div>
    ${c.example ? '<p class="exshare">EXAMPLE DATA</p>' : ''}
  </div>`
}

export function renderHome(c: Cohort) {
  const yy = String(c.year).slice(2)
  document.title = `Wrapped ’${yy}: @${c.host}’s followers, counted`
  const t = c.totals
  const novels = Math.round(t.words / NOVEL_WORDS)
  const replyPct = t.posts ? Math.round((t.replies / t.posts) * 100) : 0
  const busy = c.busiestDay ? shortDate(c.busiestDay.date) : '—'
  const colors = ['var(--acid)', 'var(--pink)', 'var(--flame)', 'var(--cobalt)', 'var(--paper)', '#8d857a']
  const pairs = c.pairs.slice(0, 6).map((p, i) => `<div class="pair" data-f="${i % 2 ? 'ink' : 'paper'}">
      <a href="/${esc(p.a.handle)}">${av(p.a)}<span>@${esc(p.a.handle)}</span></a>
      <div class="mid">${num(p.ab)} ⇄ ${num(p.ba)}<small>replies each way</small></div>
      <a href="/${esc(p.b.handle)}">${av(p.b)}<span>@${esc(p.b.handle)}</span></a>
    </div>`).join('')

  app().innerHTML = `${c.example ? '<div class="exbar">Example data. Fictional followers, for preview only. Not a count of real accounts.</div>' : ''}
  <div class="wrap">
    <header class="top">
      <div class="bar mono"><span>Wrapped ’${yy}</span><span>@${esc(c.host)}’s followers</span></div>
      <h1>Your year on X, <em>counted.</em></h1>
      <p class="lede">A ${c.year} wrapped for the people who follow <b>@${esc(c.host)}</b>. <b>${num(c.counted)}</b> of you are counted so far, <b>${num(t.posts)}</b> posts between you.</p>
      <form class="find" id="find" autocomplete="off">
        <label class="mono" for="q">Find yours</label>
        <div class="field"><span>@</span><input id="q" name="q" placeholder="your handle" maxlength="20" autocapitalize="none" autocorrect="off" spellcheck="false" aria-label="Your X handle"><button type="submit">See my wrapped</button></div>
        <div class="sug" id="sug"></div>
        <div class="res" id="res" role="status"></div>
      </form>
    </header>
    <section class="band">
      <div class="num wide" data-f="cobalt"><b>${num(t.posts)}</b><span>posts from ${num(c.counted)} people. ${replyPct}% of them were replies.</span></div>
      <div class="num" data-f="acid"><b>${big(t.views)}</b><span>views on what you all wrote</span></div>
      <div class="num" data-f="flame"><b>${big(t.likes)}</b><span>likes collected</span></div>
      <div class="num" data-f="pink"><b>${big(t.words)}</b><span>words typed. ${novels >= 1 ? `That’s about ${num(novels)} novels.` : 'Short of one novel between you.'}</span></div>
      <div class="num" data-f="paper"><b>${num(t.laughs)}</b><span>posts with a lol, lmao, haha or 😂</span></div>
      <div class="num" data-f="forest"><b>${num(t.gifs)}</b><span>GIFs, next to ${num(t.photos)} photos</span></div>
      <div class="num" data-f="ink"><b>${esc(busy)}</b><span>the busiest day: ${num(c.busiestDay?.posts ?? 0)} posts between you</span></div>
    </section>
    <h2>The rankings</h2>
    <p class="sub">Among the ${num(c.counted)} followers counted so far. Tap anyone to open their year.</p>
    <div class="boards">${boards(c)}</div>
    ${pairs ? `<h2>It goes both ways</h2><p class="sub">Followers who spent the year in each other’s replies.</p><div class="pairs">${pairs}</div>` : ''}
    <h2>The crowd</h2>
    <p class="sub">What @${esc(c.host)}’s followers look like as a group.</p>
    <div class="crowd">
      <div class="stack">
        <div class="box" data-f="ink">
          <h3>What kind of posters</h3>
          <div class="split">${c.personas.map((p, i) => `<button type="button" data-p="${i}" style="flex:${p.count};background:${colors[i % colors.length]}" aria-label="${esc(p.title)}: ${pl(p.count, 'person', 'people')}"></button>`).join('')}</div>
          <div class="key">${c.personas.map((p, i) => `<button type="button" data-p="${i}" aria-expanded="false"><i style="background:${colors[i % colors.length]}"></i>${esc(p.title)} · ${num(p.count)}</button>`).join('')}</div>
          <div class="plist" id="plist" hidden></div>
        </div>
        <div class="box" data-f="paper"><h3>The words you all reach for</h3><div class="words">${c.words.slice(0, 10).map((w) => `<span>${esc(w.word)}<small>${big(w.count)}</small></span>`).join('')}</div></div>
        <div class="box" data-f="forest"><h3>Everyone’s emoji</h3><div class="emo">${c.emojis.slice(0, 7).map((e) => `<span>${esc(e.emoji)}<small>${big(e.count)}</small></span>`).join('')}</div></div>
      </div>
      <div class="box" data-f="pink"><h3>Who this crowd replies to</h3>${c.repliedToMost.slice(0, 8).map((r, i) => `<div class="row plain"><i>${i + 1}</i><span class="h">@${esc(r.handle)}<small>from ${pl(r.from, 'follower')}</small></span><b>${num(r.replies)}</b></div>`).join('')}</div>
    </div>
    ${c.signatureWords.length ? `<h2>Signature words</h2><p class="sub">The word each person uses far more than everyone else here.</p><div class="sig">${c.signatureWords.map((s) => `<a href="/${esc(s.handle)}">@${esc(s.handle)}<b>${esc(s.word)}</b></a>`).join('')}</div>` : ''}
    <footer>Built from public posts made in ${c.year}. ${num(c.counted)} of @${esc(c.host)}’s ${num(c.followersListed)} followers are counted so far, and more are added as the count goes on. Days are counted in Pacific time. Likes and views are on posts they wrote. Reposts of other people are left out of those two.</footer>
  </div>`

  const people = c.people
  const byKey = new Map(people.map((p) => [p.handle.toLowerCase(), p]))
  const q = document.querySelector('#q') as HTMLInputElement
  const sug = document.querySelector('#sug') as HTMLElement
  const res = document.querySelector('#res') as HTMLElement
  const clean = (v: string) => v.trim().replace(/^@/, '').replace(/^https?:\/\/(www\.)?(x|twitter)\.com\//i, '').replace(/[^A-Za-z0-9_].*$/, '')
  const suggest = () => {
    const v = clean(q.value).toLowerCase()
    const list = v
      ? people.filter((p) => p.handle.toLowerCase().startsWith(v)).concat(people.filter((p) => !p.handle.toLowerCase().startsWith(v) && (p.handle.toLowerCase().includes(v) || (p.name || '').toLowerCase().includes(v)))).slice(0, 5)
      : []
    sug.innerHTML = list.map((p) => `<button type="button" data-h="${esc(p.handle)}">${av(p)}@${esc(p.handle)}</button>`).join('')
  }
  const show = (handle: string) => {
    const p = byKey.get(handle.toLowerCase())
    res.classList.add('on')
    if (!handle) {
      res.dataset.f = 'flame'
      res.innerHTML = '<p>Type your X handle first.</p>'
      return
    }
    if (!p) {
      res.dataset.f = 'flame'
      res.innerHTML = `<p>@${esc(handle)} isn’t counted yet.</p><p>${num(c.counted)} of @${esc(c.host)}’s ${num(c.followersListed)} followers are done so far. More are added as the count goes on, so check back.</p>`
      return
    }
    res.dataset.f = 'acid'
    res.innerHTML = `<div class="me">${av(p)}<div><b>${esc(p.name || p.handle)}</b><span>@${esc(p.handle)} · ${esc(p.persona)} · ${pl(p.posts, 'post')}</span></div></div>
      <div class="go"><a href="/${esc(p.handle)}"><b>The Reel</b><span>Your year as cards you tap through, ready to post.</span></a>
      <a href="/${esc(p.handle)}?alt=true"><b>The Deep Dive</b><span>Every chart and number on one page.</span></a></div>`
    sug.innerHTML = ''
  }
  q.addEventListener('input', () => { res.classList.remove('on'); suggest() })
  sug.addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest('[data-h]') as HTMLElement | null
    if (!b) return
    q.value = b.dataset.h || ''
    show(q.value)
  })
  document.querySelector('#find')?.addEventListener('submit', (e) => { e.preventDefault(); show(clean(q.value)) })

  const plist = document.querySelector('#plist') as HTMLElement
  let open = -1
  const showPersona = (i: number) => {
    open = open === i ? -1 : i
    document.querySelectorAll<HTMLElement>('[data-p]').forEach((b) => {
      const on = Number(b.dataset.p) === open
      b.classList.toggle('on', on)
      if (b.hasAttribute('aria-expanded')) b.setAttribute('aria-expanded', String(on))
    })
    plist.hidden = open < 0
    if (open < 0) return
    const title = c.personas[open].title
    const list = people.filter((p) => p.persona === title).sort((a, b) => b.posts - a.posts)
    const shown = list.slice(0, 80)
    plist.innerHTML = `<p class="cap">${pl(list.length, 'person is', 'people are')} ${esc(title)}${list.length > shown.length ? `. The ${shown.length} who posted most:` : ', most posts first:'}</p>
      <div class="ppl">${shown.map((p) => `<a href="/${esc(p.handle)}">${av(p)}@${esc(p.handle)}</a>`).join('')}</div>`
  }
  app().addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest('[data-p]') as HTMLElement | null
    if (b) showPersona(Number(b.dataset.p))
  })
  const pre = clean(new URLSearchParams(location.search).get('u') || '')
  if (pre) { q.value = pre; show(pre) }
}
