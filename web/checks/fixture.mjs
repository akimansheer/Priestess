import { createServer } from 'node:http'
import { readFile } from 'node:fs/promises'
import { extname, isAbsolute, relative, resolve, sep } from 'node:path'

const roleState = {
  mood: 'calm', resting: false, revision: 1, observed_at: 1796781600000,
  timezone: 'Asia/Shanghai', local_date: '2026-12-09', local_time: '10:00',
  mood_until: null, rest_start: null, rest_end: null,
}
const responses = {
  'GET /healthz': { status: 'ok' },
  'GET /api/devices/me': { id: 1, name: 'M6 测试设备', is_admin: false },
  'GET /api/diaries': [],
  'GET /api/role-state': roleState,
  'POST /api/conversations/default': { conversation_id: 1 },
  'GET /api/conversations/1/history': {
    messages: [{
      message_id: 1, text: '今天想聊些什么？', status: 'completed',
      role: 'assistant', reply_to_message_id: null, failure_code: null, source: 'chat',
    }],
    event_cursor: 0, avatar_visible: true, avatar_action_id: 1, actions: [], role_state: roleState,
  },
}
const mime = {
  '.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8', '.json': 'application/json',
  '.png': 'image/png', '.webp': 'image/webp', '.svg': 'image/svg+xml',
  '.woff2': 'font/woff2',
}

export function createFixtureServer(dist) {
  return createServer(async (request, response) => {
    response.setHeader('Cache-Control', 'no-store')
    try {
      const { pathname } = new URL(request.url, 'http://localhost')
      const key = `${request.method} ${pathname}`
      if (key === 'GET /api/events') {
        response.writeHead(200, { 'Content-Type': 'text/event-stream' })
        response.write(': visual fixture\n\n')
        return
      }
      if (Object.hasOwn(responses, key)) {
        response.writeHead(200, { 'Content-Type': 'application/json' })
        response.end(JSON.stringify(responses[key]))
        return
      }
      if (request.method !== 'GET' || pathname.startsWith('/api/')) {
        response.writeHead(404).end(`Unknown fixture: ${key}`)
        return
      }
      const file = resolve(dist, pathname === '/' ? 'index.html' : `.${decodeURIComponent(pathname)}`)
      const local = relative(dist, file)
      if (!local || isAbsolute(local) || local === '..' || local.startsWith(`..${sep}`)) {
        response.writeHead(404).end()
        return
      }
      const bytes = await readFile(file)
      response.writeHead(200, { 'Content-Type': mime[extname(file)] || 'application/octet-stream' })
      response.end(bytes)
    } catch (error) {
      if (['ENOENT', 'EISDIR'].includes(error.code)) response.writeHead(404).end()
      else response.writeHead(500).end(error.message)
    }
  })
}
