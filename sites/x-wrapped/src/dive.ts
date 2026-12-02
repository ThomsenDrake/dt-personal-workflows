import type { Cohort, PostRef, UserWrapped } from '../lib/types.ts'
import { app, av, big, card, esc, intent, num, pageUrl, pl, shortDate, siteName } from './format.ts'

const TYPES = [
  { k: 'originals' as const, name: 'Posts', c: '#257de0' },
  { k: 'replies' as const, name: 'Replies', c: '#f47230' },
  { k: 'quotes' as const, name: 'Quotes', c: '#00b894' },
  { k: 'retweets' as const, name: 'Reposts', c: '#f2a600' },
]

function calendar(d: UserWrapped): string {
  const counts = new Map(d.days)
  const max = Math.max(1, ...d.days.map(([, n]) => n))
  const startDow = new Date(Date.UTC(d.year, 0, 1)).getUTCDay()
  const cells: string[] = []
  for (let i = 0; i < startDow; i++) cells.push('<i class="pad"></i>')
  for (let n = 0; n < 366; n++) {
    const dt = new Date(Date.UTC(d.year, 0, 1 + n))
    if (dt.getUTCFullYear() !== d.year) break
    const date = dt.toISOString().slice(0, 10)
    if (date > d.through) {
      cells.push('<i class="future"></i>')
      continue
    }
    const count = counts.get(date) ?? 0
    const level = count === 0 ? 0 : Math.min(4, Math.ceil((count / max) * 4))
    const onStreak = d.streak && date >= d.streak.start && date <= d.streak.end && d.streak.days >= 7
    cells.push(`<i class="d lv${level}${onStreak ? ' streak' : ''}" title="${esc(shortDate(date))}: ${count}"></i>`)
  }
  return `<div class="cal" role="img" aria-label="Posts per day in ${d.year}">${cells.join('')}</div>`
}

function monthMarkup(d: UserWrapped, mode: 'posts' | 'likes' | 'views'): string {
  const vals = d.months.map((m) => (mode === 'posts' ? m.posts : mode === 'likes' ? m.likes : m.views))
  const max = Math.max(1, ...vals)
  return d.months.map((m, i) => {
    if (mode !== 'posts') {
      return `<div class="mbar" title="${esc(m.label)} ${num(vals[i])}"><i style="height:${(vals[i] / max) * 100}%;background:#257de0"></i><span>${esc(m.label)}</span></div>`
    }
    const bits = TYPES.map((ty) => `<b style="flex:${m[ty.k]};background:${ty.c}"></b>`).join('')
    return `<div class="mbar" title="${esc(m.label)} ${num(m.posts)}"><span class="stack" style="height:${(m.posts / max) * 100}%">${bits}</span><span>${esc(m.label)}</span></div>`
  }).join('')
}

function postList(posts: PostRef[], key: 'likes' | 'views' | 'replies'): string {
  const max = Math.max(1, ...posts.map((p) => p[key]))
  return posts.map((p, i) => {
    const inner = `<span class="r">${i + 1}</span><span class="tx">${esc(p.text)}<small>${esc(p.type)} · ${esc(shortDate(p.date))}</small></span><span class="val">${big(p[key])}<i style="width:${Math.max(4, (p[key] / max) * 100)}%"></i></span>`
    return p.url
      ? `<li><a href="${esc(p.url)}" target="_blank" rel="noopener">${inner}</a></li>`
      : `<li><div class="nolink">${inner}</div></li>`
  }).join('')
}

export function renderDiveShare(d: UserWrapped, _c: Cohort) {
  document.title = `${d.name}'s ${d.year} on X`
  card().hidden = false
  card().innerHTML = `<div class="sharecard diveshare">
    <div class="top2 dark"><span>@${esc(d.handle)} · ${d.year} at a glance</span><span>${esc(siteName())}</span></div>
    <h1 class="dark">${esc(d.persona.title)}</h1>
    <div class="row3">
      <div data-f="paper"><b>${num(d.totals.posts)}</b><span>posts</span></div>
      <div data-f="paper"><b>${num(d.totals.activeDays)}</b><span>active days</span></div>
      <div data-f="paper"><b>${big(d.totals.views)}</b><span>views</span></div>
    </div>
    ${d.example ? '<p class="exshare dark">EXAMPLE DATA</p>' : ''}
  </div>`
}

export function renderDive(d: UserWrapped, c: Cohort) {
  document.title = `@${d.handle} · ${d.year} at a glance`
  const t = d.totals
  const shareText = `My ${d.year} on X: ${pl(t.posts, 'post')}. Apparently I’m ${d.persona.title}.`
  const shareHref = intent(shareText, pageUrl(`/${d.handle}?alt=true`))
  app().innerHTML = `${d.example ? '<div class="exbar">Example data. This follower is fictional.</div>' : ''}
  <div class="diveapp">
    <header class="mast">
      ${av(d)}
      <div class="who2"><div><b>${esc(d.name)}</b><span class="h">@${esc(d.handle)}</span></div>${d.bio ? `<div class="bio">${esc(d.bio)}</div>` : ''}</div>
      <div class="edition"><b>Your ${d.year} on X</b>${esc(shortDate(d.range.first))} – ${esc(shortDate(d.range.last))}<span> · ${pl(d.followers, 'follower')}</span></div>
      <nav class="navl"><a href="/${esc(d.handle)}">The Reel →</a><a href="/">Rankings</a></nav>
      <a class="sharebtn" href="${esc(shareHref)}" target="_blank" rel="noopener">Post this to X</a>
    </header>
    <main class="grid">
      <section class="tile t-cal"><h2>Every day of your ${d.year}</h2><p>You posted on ${num(t.activeDays)} days. One square per day, darker means more posts. Pacific time. A ring of days is a streak of at least a week.</p>${calendar(d)}
        <dl class="facts">
          ${d.streak ? `<div><dt>Longest streak</dt><dd>${pl(d.streak.days, 'day')} <span>${esc(shortDate(d.streak.start))} – ${esc(shortDate(d.streak.end))}</span></dd></div>` : ''}
          ${d.longestGap ? `<div><dt>Longest silence</dt><dd>${pl(d.longestGap.days, 'day')} <span>${esc(shortDate(d.longestGap.start))} – ${esc(shortDate(d.longestGap.end))}</span></dd></div>` : ''}
          ${d.busiestDay ? `<div><dt>Busiest day</dt><dd>${pl(d.busiestDay.count, 'post')} <span>${esc(shortDate(d.busiestDay.date))}</span></dd></div>` : ''}
          ${d.bestMonth ? `<div><dt>Busiest month</dt><dd>${esc(d.bestMonth)}</dd></div>` : ''}
        </dl>
      </section>
      <section class="tile t-head">
        <div class="hero-l">Posts, replies, quotes and reposts</div>
        <div class="hero">${num(t.posts)}</div>
        <div class="hero-s">${d.averages.postsPerActiveDay} a day on the days you showed up</div>
        <div class="stats"><div><div class="l">Likes</div><div class="v">${big(t.likes)}</div></div><div><div class="l">Views</div><div class="v">${big(t.views)}</div></div><div><div class="l">Active days</div><div class="v">${num(t.activeDays)}</div></div></div>
        <p class="cap">What came back</p>
        <div class="stats four"><div><div class="l">Replies</div><div class="v">${big(t.repliesReceived)}</div></div><div><div class="l">Reposts</div><div class="v">${big(t.retweetsReceived)}</div></div><div><div class="l">Quotes</div><div class="v">${big(t.quotesReceived)}</div></div><div><div class="l">Bookmarks</div><div class="v">${big(t.bookmarks)}</div></div></div>
        <p class="cap">Your median post got ${pl(t.medianLikes, 'like')}; the average was ${t.avgLikes}.</p>
      </section>
      <section class="tile t-month"><div class="th"><h2>Month by month</h2><div class="seg" id="mmode"><button type="button" data-m="posts" aria-pressed="true">Posts</button><button type="button" data-m="likes" aria-pressed="false">Likes</button><button type="button" data-m="views" aria-pressed="false">Views</button></div></div><div class="mbars" id="months">${monthMarkup(d, 'posts')}</div></section>
      <section class="tile t-hours"><h2>${esc(d.chronotype.title)}</h2><p>${esc(d.chronotype.blurb)} Times are Pacific, where the days are counted.</p>
        <div class="heat">${d.heatmap.map((row, day) => `<div class="hw"><span>${['S','M','T','W','T','F','S'][day]}</span>${row.map((n) => `<i style="opacity:${n ? Math.max(0.18, n / Math.max(1, ...d.heatmap.flat())) : 0.05}" title="${n}"></i>`).join('')}</div>`).join('')}</div>
        ${d.busiestHour ? `<p class="note"><b>${esc(d.busiestWeekday?.day ?? '')}s at ${esc(d.busiestHour.label)}</b> is a busy slot (${pl(d.busiestHour.count, 'post')}).</p>` : ''}
      </section>
      <section class="tile t-mix"><div class="hero-l">What you post</div><h2 class="persona">${esc(d.persona.title)}</h2><p>${esc(d.persona.blurb)}</p>
        <div class="segbar">${TYPES.filter((ty) => t[ty.k] > 0).map((ty) => `<div style="flex:${t[ty.k]};background:${ty.c}">${d.mix[ty.k]}%</div>`).join('')}</div>
        <ul class="mixlist">${TYPES.map((ty) => `<li><i style="background:${ty.c}"></i><span>${ty.name}</span><b>${num(t[ty.k])}</b></li>`).join('')}</ul>
      </section>
      ${d.badges.length ? `<section class="tile t-badges"><h2>Your badges</h2><p>${pl(d.badges.length, 'badge')} earned on top of ${esc(d.persona.title)}.</p><ol class="badges">${d.badges.map((b) => `<li><b>${esc(b.title)}</b><span>${esc(b.blurb)}</span></li>`).join('')}</ol></section>` : ''}
      <section class="tile t-top"><div class="th"><h2>Your top posts</h2><div class="seg" id="pmode"><button type="button" data-p="byLikes" aria-pressed="true">Most liked</button><button type="button" data-p="byViews" aria-pressed="false">Most viewed</button><button type="button" data-p="byReplies" aria-pressed="false">Most replied</button></div></div><ol class="posts" id="posts">${postList(d.topPosts.byLikes, 'likes')}</ol></section>
      <section class="tile t-people"><div class="th"><h2>Your people</h2><div class="seg" id="peoplemode">${(['repliedTo','retweeted','quoted','mentioned'] as const).filter((k) => d.people[k].length).map((k, i) => `<button type="button" data-k="${k}" aria-pressed="${i === 0}">${k === 'repliedTo' ? 'Replied to' : k === 'retweeted' ? 'Reposted' : k === 'quoted' ? 'Quoted' : 'Mentioned'}</button>`).join('')}</div></div><ol class="people" id="people"></ol></section>
      <section class="tile t-words"><h2>Your words</h2><p>${pl(t.words, 'word')} written this year. These are the ones you reached for most.</p>
        <ol class="words">${d.words.slice(0, 18).map((w) => `<li><span>${esc(w.word)}</span><b>${num(w.count)}</b></li>`).join('')}</ol>
        ${d.emojis.length ? `<div class="emoji">${d.emojis.slice(0, 8).map((e) => `<div><span>${esc(e.emoji)}</span><small>${num(e.count)}</small></div>`).join('')}</div>` : ''}
        ${d.hashtags.length ? `<p class="cap">${d.hashtags.map((h) => `${esc(h.tag)} (${num(h.count)})`).join(' ')}</p>` : ''}
      </section>
    </main>
    <footer class="foot"><span>Likes and views count the ${pl(t.authored, 'post')} you wrote. Reposts of other people are left out.</span><span>Data through ${esc(shortDate(d.through))}, ${d.year}. Counted among @${esc(c.host)}’s followers.</span>${d.complete ? '' : '<span>The latest 3,200 posts were all that the timeline endpoint returned, so older posts in 2026 may be missing.</span>'}</footer>
  </div>`

  const months = document.querySelector('#months') as HTMLElement
  document.querySelector('#mmode')?.addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest('[data-m]') as HTMLButtonElement | null
    if (!b) return
    document.querySelectorAll('#mmode button').forEach((x) => x.setAttribute('aria-pressed', String(x === b)))
    months.innerHTML = monthMarkup(d, b.dataset.m as 'posts')
  })
  const posts = document.querySelector('#posts') as HTMLElement
  const keyOf = { byLikes: 'likes', byViews: 'views', byReplies: 'replies' } as const
  document.querySelector('#pmode')?.addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest('[data-p]') as HTMLButtonElement | null
    if (!b) return
    document.querySelectorAll('#pmode button').forEach((x) => x.setAttribute('aria-pressed', String(x === b)))
    const which = b.dataset.p as keyof typeof keyOf
    posts.innerHTML = postList(d.topPosts[which], keyOf[which])
  })
  const peopleEl = document.querySelector('#people') as HTMLElement
  const drawPeople = (k: 'repliedTo' | 'retweeted' | 'quoted' | 'mentioned') => {
    const rows = d.people[k]
    const max = rows[0]?.count || 1
    peopleEl.innerHTML = rows.slice(0, 8).map((r) => `<li><a href="https://x.com/${esc(r.handle)}" target="_blank" rel="noopener">@${esc(r.handle)}</a><span class="bar"><i style="width:${(r.count / max) * 100}%"></i><b>${num(r.count)}</b></span></li>`).join('')
  }
  const first = (['repliedTo', 'retweeted', 'quoted', 'mentioned'] as const).find((k) => d.people[k].length)
  if (first) drawPeople(first)
  document.querySelector('#peoplemode')?.addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest('[data-k]') as HTMLButtonElement | null
    if (!b) return
    document.querySelectorAll('#peoplemode button').forEach((x) => x.setAttribute('aria-pressed', String(x === b)))
    drawPeople(b.dataset.k as 'repliedTo')
  })
}
