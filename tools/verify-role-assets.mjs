import { createHash } from 'node:crypto'
import { readFileSync, statSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const manifest = JSON.parse(readFileSync(new URL('../assets/priestess/manifest.json', import.meta.url), 'utf8'))
const defaultRoot = fileURLToPath(new URL('../data/m6-01-2/layers/', import.meta.url))
const assetRoot = resolve(process.env.PRIESTESS_ROLE_ASSET_ROOT || defaultRoot)
const required = process.argv.includes('--require-assets') || Boolean(process.env.PRIESTESS_ROLE_ASSET_ROOT)
const layers = ['base', 'eyes', 'mouth', 'brow', 'effect']
const moods = ['calm', 'happy', 'quiet', 'tired']
const states = ['idle', 'recording', 'waiting', 'speaking']

function expect(condition, message) {
  if (!condition) throw new Error(message)
}

function sameKeys(record, keys) {
  return record && Object.keys(record).length === keys.length &&
    keys.every(key => Object.hasOwn(record, key))
}

function validateManifest() {
  const { assetVersion, schemaVersion, role, canvas, anchors, combinations, assets } = manifest
  expect(schemaVersion === 1 && /^\d+\.\d+\.\d+$/.test(assetVersion) && role === 'priestess',
    'unsupported schema version, role or asset version')
  expect(canvas?.width === 1024 && canvas.height === 1536 && canvas.density === 2, 'invalid 2x canvas')
  expect(JSON.stringify(manifest.layerOrder) === JSON.stringify(layers), 'invalid layer order')
  const anchorNames = ['origin', 'eyeLine', 'mouth', 'feet']
  expect(sameKeys(anchors, anchorNames), 'missing or unexpected anchors')
  for (const [name, point] of Object.entries(anchors)) {
    expect(Array.isArray(point) && point.length === 2 && point.every(Number.isInteger) &&
      point[0] >= 0 && point[0] < canvas.width && point[1] >= 0 && point[1] < canvas.height,
    `invalid anchor ${name}`)
  }
  const keys = moods.flatMap(mood => states.map(state => `${mood}.${state}`))
  expect(sameKeys(combinations, keys), 'expected all 16 mood/interaction combinations')
  expect(manifest.fallback === 'fallback', 'missing fallback reference')
  const referenced = new Set([manifest.fallback])
  for (const key of keys) {
    const [mood, state] = key.split('.')
    const expected = {
      base: 'base.shared',
      eyes: `eyes.${mood}`,
      mouth: `mouth.${mood}`,
      brow: `brow.${mood}`,
      effect: ['recording', 'waiting'].includes(state) ? `effect.${state}` : null,
      speakingMouth: state === 'speaking' ? `mouth.${mood}.speaking` : null,
    }
    const combination = combinations[key]
    expect(sameKeys(combination, Object.keys(expected)), `invalid layer slots for ${key}`)
    for (const [slot, id] of Object.entries(expected)) {
      expect(combination[slot] === id, `invalid ${slot} mapping for ${key}`)
      if (id !== null) referenced.add(id)
    }
  }
  expect(sameKeys(assets, [...referenced]), 'missing or unexpected layer/fallback asset references')
  for (const [id, formats] of Object.entries(assets)) {
    expect(sameKeys(formats, ['webp', 'png']), `missing WebP or PNG for ${id}`)
    for (const [format, file] of Object.entries(formats)) {
      expect(file?.path === `${id}.${format}` && /^[a-f0-9]{64}$/.test(file.sha256),
        `invalid path or SHA-256 for ${id} (${format})`)
    }
  }
}

function validateFiles() {
  const directory = statSync(assetRoot, { throwIfNoEntry: false })
  if (!directory && !required) {
    console.log('M6 manifest validated. Local artwork is absent. Existing appearance build selected.')
    return
  }
  expect(directory?.isDirectory(), `asset directory missing or invalid: ${assetRoot}`)
  for (const formats of Object.values(manifest.assets)) {
    for (const file of Object.values(formats)) {
      const absolutePath = resolve(assetRoot, file.path)
      expect(statSync(absolutePath, { throwIfNoEntry: false })?.isFile(), `missing asset: ${absolutePath}`)
      const digest = createHash('sha256').update(readFileSync(absolutePath)).digest('hex')
      expect(digest === file.sha256,
        `asset version ${manifest.assetVersion} SHA-256 mismatch: ${absolutePath}`)
    }
  }
  console.log(`M6 role assets ${manifest.assetVersion}: 16 combinations and 40 files verified.`)
}

try {
  validateManifest()
  validateFiles()
} catch (error) {
  console.error(`M6 role asset validation failed: ${error.message}`)
  process.exitCode = 1
}
