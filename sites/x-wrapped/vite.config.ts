import { copyFileSync, createReadStream, existsSync, mkdirSync, readdirSync, statSync } from 'node:fs'
import { join, normalize } from 'node:path'
import { defineConfig, type Plugin } from 'vite'

function dataFiles(): Plugin {
  const root = process.cwd()
  const dataDir = join(root, 'data')
  return {
    name: 'wrapped-data',
    configureServer(server) {
      server.middlewares.use('/data', (req, res, next) => {
        const raw = decodeURIComponent((req.url || '/').split('?')[0]).replace(/^\/+/, '')
        if (!raw || raw.includes('..') || raw === 'checkpoint.json' || raw.endsWith('.tmp')) {
          res.statusCode = 404
          res.end('Not found')
          return
        }
        const file = normalize(join(dataDir, raw))
        if (!file.startsWith(dataDir) || !existsSync(file) || !statSync(file).isFile()) {
          next()
          return
        }
        res.setHeader('content-type', raw.endsWith('.json') ? 'application/json; charset=utf-8' : 'text/javascript; charset=utf-8')
        res.setHeader('cache-control', 'no-cache')
        createReadStream(file).pipe(res)
      })
    },
    closeBundle() {
      const out = join(root, 'dist', 'data')
      mkdirSync(out, { recursive: true })
      if (!existsSync(dataDir)) return
      for (const name of readdirSync(dataDir)) {
        if (name === 'checkpoint.json' || name.endsWith('.tmp')) continue
        if (name.endsWith('.js') || name === 'manifest.json') copyFileSync(join(dataDir, name), join(out, name))
      }
    },
  }
}

export default defineConfig({
  appType: 'spa',
  plugins: [dataFiles()],
  server: { host: '127.0.0.1', port: 4179, strictPort: true },
  preview: { host: '127.0.0.1', port: 4179, strictPort: true },
})
