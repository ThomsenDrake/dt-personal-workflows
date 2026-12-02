import { mkdirSync, existsSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import puppeteer from 'puppeteer-core'

const chrome = ['/usr/bin/google-chrome', '/usr/bin/google-chrome-stable', '/usr/local/bin/google-chrome'].find((p) => existsSync(p))
if (!chrome) {
  console.error('Chrome is not installed, so share PNGs were not rendered.')
  process.exit(1)
}
const base = process.env.OG_BASE ?? 'http://127.0.0.1:4179'
const out = 'public/share'
mkdirSync(join(out, 'story'), { recursive: true })
mkdirSync(join(out, 'bento'), { recursive: true })

const handles = existsSync('data')
  ? readdirSync('data').filter((n) => n.endsWith('.js') && n !== '_cohort.js').map((n) => n.slice(0, -3))
  : []

const shots: { url: string; file: string }[] = [{ url: `${base}/?view=share&site=wrapped.draket.xyz`, file: join(out, 'home.png') }]
for (const handle of handles) {
  shots.push({ url: `${base}/${handle}?view=share&site=wrapped.draket.xyz`, file: join(out, 'story', `${handle}.png`) })
  shots.push({ url: `${base}/${handle}?alt=true&view=share&site=wrapped.draket.xyz`, file: join(out, 'bento', `${handle}.png`) })
}

const browser = await puppeteer.launch({
  executablePath: chrome,
  headless: true,
  args: ['--no-sandbox', '--disable-dev-shm-usage'],
})
const page = await browser.newPage()
await page.setViewport({ width: 1200, height: 630, deviceScaleFactor: 1 })
for (const shot of shots) {
  await page.goto(shot.url, { waitUntil: 'networkidle0', timeout: 60000 })
  await page.evaluate(() => document.fonts.ready)
  await page.screenshot({ path: shot.file, clip: { x: 0, y: 0, width: 1200, height: 630 } })
  console.log(shot.file)
}
await browser.close()
