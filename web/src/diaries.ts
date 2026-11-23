import { api } from './api'

interface Diary {
  id: number
  local_date: string
  status: 'pending' | 'running' | 'completed' | 'failed'
  body: string | null
  growth: string | null
  growth_status: 'pending' | 'persona' | 'memory' | 'rolled_back' | null
}

const states = { pending: '排队中', running: '生成中', completed: '已完成', failed: '生成失败' }
const growthStates = { pending: '待确认', persona: '交流风格已启用', memory: '已转为记忆', rolled_back: '已回退' }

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
        growth.textContent = `成长建议 · ${growthStates[item.growth_status]} · ${item.growth}`
        row.append(growth)
        const change = async (action: 'persona' | 'memory' | 'rollback') => {
          await api(`/api/diaries/${item.id}/growth`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ action }),
          })
          await refresh()
        }
        if (admin && item.growth_status === 'pending') {
          row.append(button('确认为记忆', () => change('memory')), button('启用交流风格', () => change('persona')))
        } else if (admin && item.growth_status === 'persona') {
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
