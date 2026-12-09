import { createHash } from 'node:crypto'
import { mkdir, readdir, readFile, rm, writeFile } from 'node:fs/promises'
import { once } from 'node:events'
import { networkInterfaces } from 'node:os'
import { basename, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { parseArgs } from 'node:util'
import { chromium } from 'playwright-core'
import pixelmatch from 'pixelmatch'
import pngjs from 'pngjs'
import { createFixtureServer } from './fixture.mjs'

const { PNG } = pngjs
const root = fileURLToPath(new URL('../../', import.meta.url))
const dist = join(root, 'web', 'dist')
const viewports = [{ width: 1440, height: 900 }, { width: 390, height: 844 }]
const fixedTime = '2026-12-09T10:00:00+08:00'
const { values } = parseArgs({ options: {
  runs: { type: 'string', default: '10' },
  host: { type: 'string', default: '127.0.0.1' },
  'require-artwork': { type: 'boolean' },
  'enforce-performance': { type: 'boolean' },
  'update-baseline': { type: 'boolean' },
  baseline: { type: 'string', default: join(root, 'data', 'm6-02-1', 'baseline') },
  output: { type: 'string', default: join(root, 'data', 'm6-02-1', 'latest') },
} })
const runs = Number(values.runs)
const baseline = resolve(values.baseline)
const output = resolve(values.output)

function installObservers() {
  let lcpMs = null
  let cls = 0
  let start = null
  let previous = null
  let session = 0
  const layoutShifts = []
  const lcp = new PerformanceObserver(list => recordLcp(list.getEntries()))
  const shifts = new PerformanceObserver(list => recordShifts(list.getEntries()))
  function recordLcp(entries) {
    for (const entry of entries) lcpMs = entry.startTime
  }
  function recordShifts(entries) {
    for (const entry of entries) {
      if (entry.hadRecentInput) continue
      layoutShifts.push({ value: entry.value, atMs: entry.startTime,
        elements: entry.sources.map(source => source.node?.id || source.node?.nodeName || null) })
      if (start === null || entry.startTime - previous >= 1000 || entry.startTime - start >= 5000) {
        start = entry.startTime
        session = 0
      }
      previous = entry.startTime
      session += entry.value
      cls = Math.max(cls, session)
    }
  }
  lcp.observe({ type: 'largest-contentful-paint', buffered: true })
  shifts.observe({ type: 'layout-shift', buffered: true })
  window.readVisualMetrics = () => {
    recordLcp(lcp.takeRecords())
    recordShifts(shifts.takeRecords())
    return { lcpMs, cls, layoutShifts }
  }
}

async function sample(browser, url, viewport, screenshotPath) {
  const context = await browser.newContext({
    viewport, deviceScaleFactor: 2, locale: 'zh-CN', timezoneId: 'Asia/Shanghai',
    colorScheme: 'light', reducedMotion: 'reduce', serviceWorkers: 'block',
  })
  try {
    const page = await context.newPage()
    const session = await context.newCDPSession(page)
    const artworkResponses = new Map()
    session.on('Network.responseReceived', ({ requestId, response }) => {
      if (new URL(response.url).pathname.includes('/role-assets/')) artworkResponses.set(requestId, 0)
    })
    session.on('Network.loadingFinished', ({ requestId, encodedDataLength }) => {
      if (artworkResponses.has(requestId)) artworkResponses.set(requestId, encodedDataLength)
    })
    await session.send('Network.enable')
    await session.send('Network.setCacheDisabled', { cacheDisabled: true })
    const pageErrors = []
    page.on('pageerror', error => pageErrors.push(error.message))
    page.on('response', response => {
      if (response.status() >= 400 && response.url().startsWith(url)) {
        pageErrors.push(`HTTP ${response.status()} ${new URL(response.url()).pathname}`)
      }
    })
    await page.clock.setFixedTime(new Date(fixedTime))
    await page.addInitScript(installObservers)
    await page.goto(url, { waitUntil: 'load' })
    await page.getByLabel('平静表情', { exact: true }).waitFor({ timeout: 8000 })
    await page.getByText('今天想聊些什么？', { exact: true }).waitFor({ timeout: 8000 })
    if (values['require-artwork']) {
      await page.locator('#role-expression[data-artwork-mode="layered"]').waitFor({ timeout: 8000 })
    }
    await page.evaluate(() => document.fonts.ready)
    // Leave a fixed observation window after the initial fixture settles.
    await new Promise(done => setTimeout(done, 1000))
    const metrics = await page.evaluate(() => window.readVisualMetrics())
    if (!Number.isFinite(metrics.lcpMs)) throw new Error(`LCP was not observed at ${viewport.width}px`)
    if (screenshotPath) await page.screenshot({ path: screenshotPath, animations: 'disabled' })
    if (pageErrors.length) throw new Error(pageErrors.join('\n'))
    const artworkTransferBytes = [...artworkResponses.values()].reduce((total, bytes) => total + bytes, 0)
    if (values['require-artwork'] && !artworkTransferBytes) throw new Error('No artwork network transfer observed')
    return { ...metrics, artworkTransferBytes }
  } finally {
    await context.close()
  }
}

async function compare(screenshot) {
  const name = basename(screenshot)
  const actual = PNG.sync.read(await readFile(screenshot))
  const expected = PNG.sync.read(await readFile(join(baseline, name)))
  if (actual.width !== expected.width || actual.height !== expected.height) {
    return { status: 'dimension-mismatch', actual: [actual.width, actual.height],
      expected: [expected.width, expected.height] }
  }
  const diff = new PNG({ width: actual.width, height: actual.height })
  const changedPixels = pixelmatch(expected.data, actual.data, diff.data,
    actual.width, actual.height, { threshold: 0.1 })
  if (changedPixels) {
    await writeFile(join(output, name.replace('.png', '.diff.png')), PNG.sync.write(diff))
  }
  return { status: changedPixels ? 'different' : 'match', changedPixels }
}

async function buildDigest() {
  const entries = await readdir(dist, { recursive: true, withFileTypes: true })
  const files = entries.filter(entry => entry.isFile())
    .map(entry => join(entry.parentPath, entry.name)).sort()
  const digest = createHash('sha256')
  for (const file of files) {
    const contents = await readFile(file)
    digest.update(JSON.stringify([file.slice(dist.length + 1).replaceAll('\\', '/'), contents.length]))
    digest.update(contents)
  }
  return digest.digest('hex')
}

async function main() {
  if (!Number.isInteger(runs) || runs < 1 || runs > 50) throw new Error('--runs must be an integer from 1 to 50')
  if (baseline === output) throw new Error('Baseline and output directories must differ')
  if (!Object.values(networkInterfaces()).flat().some(entry =>
    entry.family === 'IPv4' && entry.address === values.host)) {
    throw new Error('--host must be an IPv4 address assigned to this computer')
  }
  await readFile(join(dist, 'index.html')).catch(error => {
    if (error.code === 'ENOENT') throw new Error('web/dist/index.html is missing. Run npm run build first.')
    throw error
  })
  const buildSha256 = await buildDigest()
  await mkdir(output, { recursive: true })
  const server = createFixtureServer(dist)
  try {
    server.listen(0, values.host)
    await once(server, 'listening')
    const url = `http://${values.host}:${server.address().port}`
    const browser = await chromium.launch({ channel: 'msedge', headless: true, args: ['--no-proxy-server'] })
    try {
      const results = []
      for (const viewport of viewports) {
        const screenshot = join(output, `chat-${viewport.width}.png`)
        await rm(join(output, `chat-${viewport.width}.diff.png`), { force: true })
        const samples = []
        for (let run = 0; run < runs; run++) {
          samples.push(await sample(browser, url, viewport, run === 0 ? screenshot : undefined))
        }
        const sortedLcp = samples.map(value => value.lcpMs).sort((a, b) => a - b)
        const medianLcpMs = (sortedLcp[Math.floor((runs - 1) / 2)] + sortedLcp[Math.floor(runs / 2)]) / 2
        const maxCls = Math.max(...samples.map(value => value.cls))
        results.push({ viewport, screenshot, samples, medianLcpMs, maxCls,
          performancePassed: medianLcpMs <= 2500 && maxCls <= 0.1 })
      }
      if (await buildDigest() !== buildSha256) throw new Error('web/dist changed during measurement')
      if (values['update-baseline']) await mkdir(baseline, { recursive: true })
      for (const result of results) {
        if (values['update-baseline']) {
          await writeFile(join(baseline, basename(result.screenshot)), await readFile(result.screenshot))
          result.comparison = { status: 'baseline-updated' }
        } else {
          result.comparison = await compare(result.screenshot).catch(error => {
            if (error.code === 'ENOENT') return { status: 'missing-baseline' }
            throw error
          })
        }
        console.log(`${result.viewport.width}px: LCP median ${result.medianLcpMs.toFixed(1)} ms, CLS max ${result.maxCls.toFixed(4)}, ${result.comparison.status}`)
      }
      const report = { browser: browser.version(), host: values.host, buildSha256, fixedTime,
        runs, cacheDisabled: true, throttling: false, results }
      await writeFile(join(output, 'report.json'), JSON.stringify(report, null, 2) + '\n')
      if (results.some(r => !['match', 'baseline-updated'].includes(r.comparison.status))) {
        throw new Error(`Screenshot comparison failed. See ${join(output, 'report.json')}`)
      }
      if (values['enforce-performance'] && results.some(result => !result.performancePassed)) {
        throw new Error(`LCP or CLS budget exceeded. See ${join(output, 'report.json')}`)
      }
    } finally {
      await browser.close()
    }
  } finally {
    server.closeAllConnections()
    await new Promise(done => server.close(done))
  }
}

main().catch(error => {
  console.error(error.message)
  process.exitCode = 1
})
