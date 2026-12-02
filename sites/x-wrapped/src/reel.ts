import type { Cohort, UserWrapped } from '../lib/types.ts'
import { app, av, big, card, esc, intent, num, pageUrl, pl, shortDate, siteName } from './format.ts'

type Card = { id: string; f: string; title: string; html: string }

function mix(d: UserWrapped): string {
  const parts = [
    ['Originals', d.totals.originals, d.mix.originals, 'var(--c1)'],
    ['Replies', d.totals.replies, d.mix.replies, 'var(--c2)'],
    ['Quote posts', d.totals.quotes, d.mix.quotes, 'var(--c3)'],
    ['Reposts', d.totals.retweets, d.mix.retweets, 'var(--c4)'],
  ] as const
  return `<div class="mixbar">${parts.filter((p) => p[1] > 0).map((p) => `<i style="flex:${p[1]};background:${p[3]}">${p[2] >= 11 ? `${p[2]}%` : ''}</i>`).join('')}</div>
    <div class="leg">${parts.map((p) => `<span><i style="background:${p[3]}"></i>${p[0]} <b>${num(p[1])}</b> ${p[2]}%</span>`).join('')}</div>`
}

function cards(d: UserWrapped, c: Cohort): Card[] {
  const t = d.totals
  const out: Card[] = []
  const media = [t.photos ? pl(t.photos, 'photo') : '', t.gifs ? pl(t.gifs, 'GIF') : '', t.videos ? pl(t.videos, 'video') : ''].filter(Boolean).join(', ')
  out.push({
    id: 'open', f: 'ink', title: 'Opening',
    html: `<div class="who">${av(d)}<div><div class="nm">${esc(d.name)}</div><div class="sub">@${esc(d.handle)} · ${pl(d.followers, 'follower')}</div></div></div>
      <div><div class="lab">Your ${d.year}, in</div><div class="hero hi">${num(t.posts)}</div><p class="h2">${t.posts === 1 ? 'post' : 'posts'}, counted and sorted.</p></div>
      <div class="tiles">
        <div class="tile"><b>${num(t.activeDays)}</b><span>active days, ${esc(shortDate(d.range.first))} – ${esc(shortDate(d.range.last))}</span></div>
        <div class="tile"><b>${d.averages.postsPerActiveDay}</b><span>posts per active day</span></div>
        <div class="tile"><b>${num(t.words)}</b><span>words typed</span></div>
        <div class="tile"><b>${media ? esc(media.split(',')[0]) : num(t.mediaPosts)}</b><span>${media ? 'and the rest of the media' : 'posts with media'}</span></div>
      </div>
      <p class="cue">Tap right to begin</p>`,
  })
  const bare = d.persona.title.replace(/^The\s+/i, '')
  const ratio = d.mix.replies >= d.mix.originals && t.originals
    ? `For every original post, you wrote <b>${(Math.round((t.replies / t.originals) * 10) / 10).toString()}</b> replies.`
    : d.mix.retweets >= 50 && t.authored
      ? `For every post you wrote yourself, you reposted <b>${(Math.round((t.retweets / t.authored) * 10) / 10).toString()}</b> from someone else.`
      : ''
  out.push({
    id: 'persona', f: 'paper', title: 'Your type',
    html: `<div class="lab">You are ${/^The\s/i.test(d.persona.title) ? 'the' : ''}</div><div class="hero hi">${esc(bare)}</div><p>${esc(d.persona.blurb)}</p>${ratio ? `<p class="h2">${ratio}</p>` : ''}${mix(d)}`,
  })
  if (d.badges.length) {
    out.push({
      id: 'badges', f: 'forest', title: 'Your badges',
      html: `<div class="lab">${esc(d.persona.title)} also earned</div><div class="hero hi">${pl(d.badges.length, 'badge')}</div>
        <ol class="bdg">${d.badges.map((b, i) => `<li><i>${String(i + 1).padStart(2, '0')}</i><div><b>${esc(b.title)}</b><span>${esc(b.blurb)}</span></div></li>`).join('')}</ol>`,
    })
  }
  if (d.findings.length) {
    out.push({
      id: 'findings', f: 'pink', title: 'Where you stand out',
      html: d.findings.map((f) => `<div class="find"><div class="lab">${esc(f.kicker)} · ${f.rank} of ${num(f.of)}</div><div class="hero hi">${esc(f.big)}</div><p>${esc(f.line)}</p></div>`).join(''),
    })
  }
  const people = d.persona.id === 'curator' && d.people.retweeted.length ? d.people.retweeted : d.people.repliedTo
  const peopleLabel = d.persona.id === 'curator' && d.people.retweeted.length ? 'You amplified' : 'You replied to'
  if (people.length) {
    out.push({
      id: 'people', f: 'acid', title: 'Your people',
      html: `<div class="lab">${peopleLabel}</div><div class="hero hi">@${esc(people[0].handle)}</div><p>${num(people[0].count)} times, more than anyone else.</p>
        <ol class="plist2">${people.slice(0, 5).map((p) => `<li><span>@${esc(p.handle)}</span><b>${num(p.count)}</b></li>`).join('')}</ol>`,
    })
  }
  const top = d.topPosts.byLikes[0]
  if (top) {
    const href = top.url ? ` href="${esc(top.url)}" target="_blank" rel="noopener"` : ''
    out.push({
      id: 'top', f: 'flame', title: 'Biggest post',
      html: `<div class="lab">Most likes on one post</div><div class="hero hi">${pl(top.likes, 'like')}</div>
        <a class="quote"${href}>${esc(top.text)}</a><p class="sub2">${esc(shortDate(top.date))} · ${big(top.views)} views</p>`,
    })
  }
  out.push({
    id: 'reach', f: 'cobalt', title: 'Reach',
    html: `<div class="lab">Views on what you wrote</div><div class="hero hi">${big(t.views)}</div>
      <div class="tiles"><div class="tile"><b>${big(t.likes)}</b><span>likes</span></div><div class="tile"><b>${big(t.repliesReceived)}</b><span>replies back</span></div><div class="tile"><b>${num(t.medianLikes)}</b><span>median likes</span></div><div class="tile"><b>${t.avgLikes}</b><span>average likes</span></div></div>`,
  })
  if (d.busiestHour) {
    const max = Math.max(1, ...d.hours)
    out.push({
      id: 'when', f: 'forest', title: 'Your clock',
      html: `<div class="lab">${esc(d.chronotype.title)}</div><div class="hero hi">${esc(d.busiestHour.label)}</div><p>${esc(d.chronotype.blurb)} ${d.chronotype.share}% of posts landed in that window. Times are Pacific.</p>
        <div class="hours">${d.hours.map((n, h) => `<i style="height:${Math.max(4, (n / max) * 100)}%" class="${h === d.busiestHour?.hour ? 'pk' : ''}" title="${h}:00 ${n}"></i>`).join('')}</div>`,
    })
  }
  if (d.busiestDay) {
    out.push({
      id: 'day', f: 'pink', title: 'Busiest day',
      html: `<div class="lab">${esc(d.busiestWeekday?.day ?? '')}s are the big weekday</div><div class="hero hi">${esc(shortDate(d.busiestDay.date))}</div><p>${pl(d.busiestDay.count, 'post')} that day. ${d.bestMonth ? `${esc(d.bestMonth)} was the busiest month.` : ''}</p>`,
    })
  }
  if (d.streak && d.streak.days >= 2) {
    out.push({
      id: 'streak', f: 'flame', title: 'Streak',
      html: `<div class="lab">${esc(shortDate(d.streak.start))} – ${esc(shortDate(d.streak.end))}</div><div class="hero hi">${pl(d.streak.days, 'day')}</div><p>in a row without missing one.</p>`,
    })
  }
  if (d.longestGap && d.longestGap.days >= 2) {
    out.push({
      id: 'gap', f: 'ink', title: 'The silence',
      html: `<div class="lab">${esc(shortDate(d.longestGap.start))} – ${esc(shortDate(d.longestGap.end))}</div><div class="hero hi">${pl(d.longestGap.days, 'day')}</div><p>quiet, the longest gap between posts.</p>`,
    })
  }
  if (d.words.length) {
    out.push({
      id: 'words', f: 'paper', title: 'Your words',
      html: `<div class="lab">${num(t.words)} words typed</div><div class="wordcloud">${d.words.slice(0, 8).map((w) => `<span>${esc(w.word)}<small>${num(w.count)}</small></span>`).join('')}</div>
        ${d.emojis.length ? `<p class="emo2">${d.emojis.slice(0, 6).map((e) => `${esc(e.emoji)} <small>${num(e.count)}</small>`).join('  ')}</p>` : ''}`,
    })
  }
  const maxM = Math.max(1, ...d.months.map((m) => m.posts))
  out.push({
    id: 'months', f: 'cobalt', title: 'Month by month',
    html: `<div class="lab">${esc(d.bestMonth ?? '')} peak</div><div class="mbars">${d.months.map((m) => `<div><i style="height:${(m.posts / maxM) * 100}%"></i><span>${esc(m.label)}</span></div>`).join('')}</div>`,
  })
  const shareText = `My ${d.year} on X: ${pl(t.posts, 'post')}. Apparently I’m ${d.persona.title}.`
  const shareUrl = pageUrl(`/${d.handle}`)
  out.push({
    id: 'fin', f: 'ink', title: 'Your card',
    html: `<div class="who">${av(d)}<div><div class="nm">${esc(d.name)}</div><div class="sub">@${esc(d.handle)} · ${d.year} · ${esc(d.persona.title)}</div></div></div>
      <div class="hero hi">${num(t.posts)}</div>
      <p>${pl(t.posts, 'post')} · ${big(t.views)} views · ${esc(d.persona.title)}</p>
      ${d.badges.length ? `<p class="sub2">${d.badges.map((b) => esc(b.title)).join(' · ')}</p>` : ''}
      <div class="go"><a href="${esc(intent(shareText, shareUrl))}" target="_blank" rel="noopener"><b>Post this</b><span>Share the year on X.</span></a>
      <a href="/${esc(d.handle)}?alt=true"><b>Deep dive</b><span>Every chart on one page.</span></a></div>
      <p class="sub2">${esc(siteName())} · among @${esc(c.host)}’s followers</p>`,
  })
  if (!d.complete) {
    out[0].html += '<p class="sub2">The timeline stopped at the latest 3,200 posts, so earlier months may be missing.</p>'
  }
  return out
}

export function renderReelShare(d: UserWrapped, _c: Cohort) {
  document.title = `${d.name}'s ${d.year} on X`
  card().hidden = false
  const bare = d.persona.title.replace(/^The\s+/i, '')
  card().innerHTML = `<div class="sharecard reelshare" data-f="ink">
    <div class="top2"><span>@${esc(d.handle)} · ${d.year}</span><span>${esc(siteName())}</span></div>
    <div class="lab">I am ${/^The\s/i.test(d.persona.title) ? 'the' : ''}</div>
    <h1>${esc(bare)}</h1>
    <div class="row3">
      <div data-f="cobalt"><b>${num(d.totals.posts)}</b><span>posts</span></div>
      <div data-f="acid"><b>${big(d.totals.views)}</b><span>views</span></div>
      <div data-f="flame"><b>${d.streak ? pl(d.streak.days, 'day') : big(d.totals.likes)}</b><span>${d.streak ? 'longest streak' : 'likes'}</span></div>
    </div>
    ${d.example ? '<p class="exshare">EXAMPLE DATA</p>' : ''}
  </div>`
}

export function renderReel(d: UserWrapped, c: Cohort) {
  document.title = `${d.name}'s ${d.year} in posts`
  const list = cards(d, c)
  const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches
  app().innerHTML = `${d.example ? '<div class="exbar">Example data. This follower is fictional.</div>' : ''}
    <div class="reelapp">
      <nav class="idx" aria-label="Cards">${list.map((item, i) => `<button type="button" data-go="${i}"><span>${String(i + 1).padStart(2, '0')}</span>${esc(item.title)}</button>`).join('')}</nav>
      <div class="stagewrap">
        <div class="reelbar"><a href="/">Rankings</a><a href="/${esc(d.handle)}?alt=true">Deep dive</a><span id="pos"></span></div>
        <div class="stage" id="stage" tabindex="0">${list.map((item, i) => `<section class="card${i === 0 ? ' on' : ''}" data-f="${item.f}" aria-hidden="${i === 0 ? 'false' : 'true'}"><div class="hd"><span>${esc(item.title)}</span><span>${esc(siteName())}</span></div><div class="body">${item.html}</div></section>`).join('')}</div>
        <div class="reelnav"><button type="button" id="prev" aria-label="Previous card">←</button><button type="button" id="next" aria-label="Next card">→</button></div>
      </div>
    </div>`
  const stage = document.querySelector('#stage') as HTMLElement
  const sections = Array.from(stage.querySelectorAll<HTMLElement>('.card'))
  let i = 0
  let paused = reduced
  const paint = () => {
    sections.forEach((s, k) => {
      s.classList.toggle('on', k === i)
      s.setAttribute('aria-hidden', k === i ? 'false' : 'true')
    })
    document.querySelectorAll<HTMLButtonElement>('[data-go]').forEach((b) => b.classList.toggle('on', Number(b.dataset.go) === i))
    const pos = document.querySelector('#pos')
    if (pos) pos.textContent = `${i + 1} / ${list.length}`
  }
  const go = (n: number) => { i = (n + list.length) % list.length; paint() }
  document.querySelector('#next')?.addEventListener('click', () => go(i + 1))
  document.querySelector('#prev')?.addEventListener('click', () => go(i - 1))
  app().addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest('[data-go]') as HTMLElement | null
    if (b) go(Number(b.dataset.go))
  })
  let x0 = 0
  stage.addEventListener('pointerdown', (e) => { x0 = e.clientX })
  stage.addEventListener('pointerup', (e) => {
    const t = e.target as HTMLElement
    if (t.closest('a, button')) return
    const dx = e.clientX - x0
    if (dx > 40) go(i - 1)
    else if (dx < -40) go(i + 1)
    else if (Math.abs(dx) < 12) go(e.clientX < stage.getBoundingClientRect().left + stage.clientWidth * 0.28 ? i - 1 : i + 1)
  })
  window.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowRight') go(i + 1)
    else if (e.key === 'ArrowLeft') go(i - 1)
    else if (e.key === ' ') { e.preventDefault(); paused = !paused }
  })
  if (!reduced) {
    window.setInterval(() => { if (!paused && !document.hidden) go(i + 1) }, 8000)
  }
  paint()
}
