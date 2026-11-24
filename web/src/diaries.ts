import { api } from './api'

interface Diary {
  id: number
  local_date: string
  status: 'pending' | 'running' | 'completed' | 'failed'
  body: string | null
  growth: string | null
  growth_status: 'pending' | 'persona' | 'memory' | 'rolled_back' | null
  version: number | null
  current_style: number
}

const states = { pending: '排队中', running: '生成中', completed: '已完成', failed: '生成失败' }
const growthStates = { pending: '待确认', persona: '交流风格已启用', memory: '已转为记忆', rolled_back: '已回退' }

interface Evidence {
  message_id: number
  start: number
  quote: string
}

interface Preview {
  date: string
  candidate: string
  current_style: string | null
  next_style: string
  evidence: Evidence[]
  sources: { id: number, body: string }[]
  preview: string
}

export async function renderDiaries(admin: boolean, run: (action: () => Promise<void>) => Promise<void>): Promise<void> {
  const panel = document.querySelector<HTMLDetailsElement>('#diary-panel')!
  const queue = document.querySelector<HTMLButtonElement>('#queue-diary')!
  const feedback = document.querySelector<HTMLParagraphElement>('#diary-feedback')!
  const list = document.querySelector<HTMLUListElement>('#diaries')!
  list.replaceChildren()
  feedback.textContent = ''
  panel.hidden = false
  queue.hidden = !admin

  function button(label: string, action: () => Promise<void>): HTMLButtonElement {
    const control = document.createElement('button')
    control.type = 'button'
    control.textContent = label
    control.onclick = () => void run(action)
    return control
  }

  async function refresh(): Promise<void> {
    const items = await api<Diary[]>('/api/diaries')
    list.replaceChildren()
    if (!items.length) {
      const empty = document.createElement('li')
      empty.textContent = '暂无日记'
      list.append(empty)
    }
    for (const item of items) {
      const row = document.createElement('li')
      const heading = document.createElement('p')
      heading.textContent = `${item.local_date} · ${states[item.status]}`
      row.append(heading)
      if (item.body) {
        const body = document.createElement('p')
        body.textContent = item.body
        row.append(body)
      }
      if (admin && item.status === 'failed') {
        row.append(button('重试生成', async () => {
          await api(`/api/diaries/${item.id}/retry`, { method: 'POST' })
          await refresh()
        }))
      }
      if (item.growth && item.growth_status) {
        const growth = document.createElement('p')
        const version = item.version === null ? '' : ` · 版本 ${item.version}${item.current_style ? '（当前）' : ''}`
        growth.textContent = `成长建议 · ${growthStates[item.growth_status]}${version} · ${item.growth}`
        row.append(growth)
        const path = `/api/diaries/${item.id}/growth`
        const change = async (action: 'persona' | 'memory' | 'rollback', preview?: string, evidence?: Evidence[]) => {
          await api(path, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ action, preview, evidence, version: action === 'rollback' ? item.version : undefined }),
          })
          await refresh()
        }
        const detail = document.createElement('section')
        row.append(button('查看证据与预览', async () => {
          detail.replaceChildren()
          const data = await api<Preview>(path)
          const editable = admin && item.growth_status === 'pending'
          const selected = [...data.evidence]
          function paragraph(text: string) {
            const p = document.createElement('p')
            p.textContent = text
            return p
          }
          detail.append(paragraph(`当前交流风格 · ${data.current_style ?? '基础人格'}`))
          if (item.growth_status === 'pending') {
            detail.append(paragraph(`启用后风格 · ${data.next_style}`), paragraph(`转为记忆 · ${data.candidate}`))
          }
          const citations = document.createElement('div')
          const approve = button('启用交流风格', () => change('persona', data.preview, selected))
          const promote = button('确认为记忆', () => change('memory', data.preview, selected))
          function draw() {
            citations.replaceChildren()
            if (!selected.length) citations.append(paragraph('证据归属未确认'))
            selected.forEach((ref, index) => {
              const p = paragraph(`${data.date} · 消息 ${ref.message_id} · ${ref.quote}`)
              p.style.whiteSpace = 'pre-wrap'
              if (editable) p.append(button('移除片段', async () => { selected.splice(index, 1); draw() }))
              citations.append(p)
            })
            approve.disabled = promote.disabled = !selected.length
          }
          draw()
          detail.append(citations)
          if (!editable) return
          if (data.sources.length) {
            const source = document.createElement('select')
            source.setAttribute('aria-label', '证据来源')
            for (const entry of data.sources) source.add(new Option(`来源消息 ${entry.id}`, String(entry.id)))
            const original = document.createElement('textarea')
            original.readOnly = true
            original.setAttribute('aria-label', '消息原文，选中要引用的片段')
            original.value = data.sources[0].body
            source.onchange = () => { original.value = data.sources[source.selectedIndex].body }
            detail.append(source, original, button('添加选中的原文', async () => {
              const entry = data.sources[source.selectedIndex]
              // Textarea selection uses UTF-16 and normalizes CRLF. Store original Unicode code point offsets.
              const units = entry.body.match(/\r\n|[\s\S]/gu) ?? []
              const normalizedPrefix = original.value.slice(0, original.selectionStart)
              const first = Array.from(normalizedPrefix).length
              const count = Array.from(original.value.slice(original.selectionStart, original.selectionEnd)).length
              const start = Array.from(units.slice(0, first).join('')).length
              const quote = units.slice(first, first + count).join('')
              if (!quote.trim() || Array.from(quote).length > 160 || selected.length >= 3) {
                throw new Error('请选择 1～160 字的连续原文，每条建议最多三段')
              }
              if (selected.some(r => r.message_id === entry.id && r.start === start && r.quote === quote)) {
                throw new Error('已选择该片段')
              }
              selected.push({ message_id: entry.id, start, quote })
              draw()
            }))
          }
          detail.append(approve, promote)
        }), detail)
        if (admin && item.current_style && item.growth_status === 'persona') {
          row.append(button('回退交流风格', () => change('rollback')))
        }
      }
      list.append(row)
    }
  }

  queue.onclick = () => void run(async () => {
    const result = await api<{ job_id: number | null }>('/api/diaries/queue', { method: 'POST' })
    feedback.textContent = result.job_id === null ? '上一日暂无可用对话' : '已检查上一日日记'
    await refresh()
  })
  document.querySelector<HTMLButtonElement>('#refresh-diaries')!.onclick = () => void run(refresh)
  await refresh()
}
