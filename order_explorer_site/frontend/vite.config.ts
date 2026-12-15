import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import path from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const require = createRequire(import.meta.url)

// maplibre-gl v6 loads its render engine from separate ESM files at runtime:
// maplibre-gl-worker.mjs, which in turn `import`s ./maplibre-gl-shared.mjs.
// Vite/rolldown does NOT bundle runtime-loaded workers, so those files are
// never emitted and the browser gets index.html (text/html) back for them.
// Emit both, unhashed and co-located under /maplibre/, so the worker's relative
// shared-import resolves. pages/WorldMap.tsx points setWorkerUrl() here.
function maplibreWorkerAssets() {
  const dist = path.join(path.dirname(require.resolve('maplibre-gl/package.json')), 'dist')
  return {
    name: 'maplibre-worker-assets',
    generateBundle() {
      for (const f of ['maplibre-gl-worker.mjs', 'maplibre-gl-shared.mjs']) {
        // @ts-expect-error — Rollup plugin context on `this` in generateBundle
        this.emitFile({ type: 'asset', fileName: `maplibre/${f}`, source: readFileSync(path.join(dist, f), 'utf8') })
      }
    },
  }
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss(), maplibreWorkerAssets()],
  server: {
    proxy: {
      '/api/explorer': {
        target: 'http://localhost:8015',
        changeOrigin: true,
        // Append the caller to X-Forwarded-For so the backends' access log
        // (Security page) sees who is really calling, not this proxy.
        xfwd: true,
        rewrite: (path) => path.replace(/^\/api\/explorer/, ''),
      },
      '/api/chatty': {
        target: 'http://localhost:8016',
        changeOrigin: true,
        xfwd: true,
        ws: true,
      },
    },
  },
  preview: {
    // Trusts all Host headers rather than hardcoding one deployer's domain.
    // Safe here: in the Docker Compose deployment (see ../../docker-compose.yml)
    // `vite preview`'s dev-only use is superseded by a dedicated nginx image,
    // and this config's own `npm run preview` is only ever reached through a
    // trusted reverse proxy on an internal network, never exposed directly.
    allowedHosts: true,
  },
})
