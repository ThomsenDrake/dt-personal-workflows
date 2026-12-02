import { existsSync } from 'node:fs'
import { join } from 'node:path'
import { buildExample } from '../lib/example.ts'
import { writeWrapped } from '../lib/write.ts'

const force = process.argv.includes('--force')
const out = 'data/sample'
const checkpoint = join(out, 'checkpoint.json')
if (existsSync(checkpoint) && !force) {
  console.error(`Refusing to overwrite preview files while ${checkpoint} exists. Delete it, or pass --force.`)
  process.exit(1)
}
const { cohort, users } = buildExample()
writeWrapped(out, cohort, users)
console.log(`Wrote EXAMPLE DATA for ${users.length} fictional followers (${cohort.followersListed} listed).`)
