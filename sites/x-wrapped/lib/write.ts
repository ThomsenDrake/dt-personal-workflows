import { mkdirSync, readdirSync, renameSync, unlinkSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { manifestOf } from './cohort.ts'
import type { Cohort, UserWrapped } from './types.ts'

function json(value: unknown): string {
  return JSON.stringify(value).replace(/</g, '\\u003c')
}

/** Write the files the site actually loads. Removes follower files that are no longer counted. */
export function writeWrapped(dir: string, cohort: Cohort, users: UserWrapped[]) {
  mkdirSync(dir, { recursive: true })
  const keep = new Set<string>(['_cohort.js', 'manifest.json', ...users.map((u) => `${u.handle.toLowerCase()}.js`)])
  for (const name of readdirSync(dir)) {
    if (!keep.has(name) && (name.endsWith('.js') || name === 'manifest.json')) unlinkSync(join(dir, name))
  }
  const banner = cohort.example
    ? '/* EXAMPLE DATA. Fictional followers for local preview. Not a count of real accounts. */\n'
    : ''
  writeFileSync(join(dir, '_cohort.js'), `${banner}window.WRAPPED_COHORT = ${json(cohort)};\n`)
  for (const user of users) {
    const note = user.example ? '/* EXAMPLE DATA. Fictional follower for local preview. Not a real account. */\n' : ''
    writeFileSync(join(dir, `${user.handle.toLowerCase()}.js`), `${note}window.WRAPPED_DATA = ${json(user)};\n`)
  }
  const manifestPath = join(dir, 'manifest.json.tmp')
  writeFileSync(manifestPath, `${JSON.stringify(manifestOf(cohort, users), null, 2)}\n`)
  renameSync(manifestPath, join(dir, 'manifest.json'))
}
