import type { Cohort, UserWrapped } from '../lib/types.ts'
import { app } from './format.ts'
import { renderHome, renderHomeShare, renderMissing } from './home.ts'
import { renderDive, renderDiveShare } from './dive.ts'
import { renderReel, renderReelShare } from './reel.ts'

function loadScript(src: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const s = document.createElement('script')
    s.src = src
    s.async = false
    s.onload = () => resolve()
    s.onerror = () => reject(new Error(src))
    document.head.appendChild(s)
  })
}

function pathHandle(): string {
  const path = decodeURIComponent(location.pathname).replace(/\/+$/, '') || '/'
  if (path === '/' || path === '/index.html') return ''
  return path.slice(1)
}

async function boot() {
  document.body.className = ''
  try {
    await loadScript('/data/_cohort.js')
  } catch {
    app().innerHTML = '<p class="boot">No cohort file yet. Real counts land in data/_cohort.js. The labeled sample is in data/sample/.</p>'
    return
  }
  const cohort = window.WRAPPED_COHORT
  if (!cohort) {
    app().innerHTML = '<p class="boot">The cohort file did not load.</p>'
    return
  }
  const params = new URLSearchParams(location.search)
  const share = params.get('view') === 'share'
  const alt = params.get('alt') === 'true'
  const handle = pathHandle()
  if (!handle) {
    document.body.classList.add(share ? 'share' : 'home')
    if (share) renderHomeShare(cohort)
    else renderHome(cohort)
    return
  }
  if (!/^[\w]{1,20}$/.test(handle)) {
    document.body.classList.add('home')
    renderMissing(cohort, handle)
    return
  }
  try {
    await loadScript(`/data/${handle.toLowerCase()}.js`)
  } catch {
    document.body.classList.add('home')
    renderMissing(cohort, handle)
    return
  }
  const user = window.WRAPPED_DATA
  if (!user || user.handle.toLowerCase() !== handle.toLowerCase()) {
    document.body.classList.add('home')
    renderMissing(cohort, handle)
    return
  }
  if (share) {
    document.body.classList.add('share', alt ? 'share-dive' : 'share-reel')
    if (alt) renderDiveShare(user, cohort)
    else renderReelShare(user, cohort)
    return
  }
  document.body.classList.add(alt ? 'dive' : 'reel')
  if (alt) renderDive(user, cohort)
  else renderReel(user, cohort)
}

void boot()

export type { Cohort, UserWrapped }
