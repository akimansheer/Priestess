import { existsSync, readFileSync, statSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'

const root = fileURLToPath(new URL('../', import.meta.url))
const assetRoot = resolve(process.env.PRIESTESS_ROLE_ASSET_ROOT || resolve(root, 'data/m6-01-2/layers'))
const manifest = JSON.parse(readFileSync(resolve(root, 'assets/priestess/manifest.json'), 'utf8'))
const moduleId = '\0virtual:role-artwork'
const prefix = `role-assets/v${manifest.assetVersion}`
const combinations = Object.fromEntries(Object.entries(manifest.combinations)
  .filter(([key]) => key.endsWith('.idle') || key.endsWith('.waiting')))
const ids = new Set([manifest.fallback, ...Object.values(combinations)
  .flatMap(row => manifest.layerOrder.map(layer => row[layer])).filter(Boolean)])
const assets = Object.fromEntries([...ids].map(id => [id, manifest.assets[id].webp.path]))
const fallbackPng = manifest.assets[manifest.fallback].png.path
const files = new Set([...Object.values(assets), fallbackPng])

export default defineConfig(({ command }) => ({
  plugins: [{
    name: 'priestess-role-artwork',
    resolveId(id) {
      if (id === 'virtual:role-artwork') return moduleId
    },
    load(id) {
      if (id !== moduleId) return
      const artwork = existsSync(assetRoot) ? {
        prefix, canvas: manifest.canvas, layerOrder: manifest.layerOrder,
        combinations, assets, fallback: manifest.fallback, fallbackPng,
      } : null
      return `export default ${JSON.stringify(artwork)}`
    },
    buildStart() {
      if (command !== 'build' || !existsSync(assetRoot)) return
      for (const file of files) {
        this.emitFile({ type: 'asset', fileName: `${prefix}/${file}`, source: readFileSync(resolve(assetRoot, file)) })
      }
    },
    configureServer(server) {
      server.middlewares.use((request, response, next) => {
        const url = new URL(request.url, 'http://localhost')
        const file = url.pathname.slice(prefix.length + 2)
        if (!url.pathname.startsWith(`/${prefix}/`) || !files.has(file)) return next()
        const source = resolve(assetRoot, file)
        if (!statSync(source, { throwIfNoEntry: false })?.isFile()) return next()
        response.setHeader('Content-Type', file.endsWith('.png') ? 'image/png' : 'image/webp')
        response.end(readFileSync(source))
      })
    },
  }],
}))
