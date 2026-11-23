import { api } from './api'

const labels = { nickname: '称呼', distance: '对话距离', agreement: '约定', memory: '记忆' }
const limits = { nickname: 24, distance: 100, agreement: 300, memory: 300 }
type Kind = keyof typeof labels

interface Memory {
  id: number
  kind: Kind
  body: string
  status: 'pending' | 'active'
  source_message_id: number | null
}

function json(method: string, data: object): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) }
}

export async function renderMemories(run: (action: () => Promise<void>) => Promise<void>): Promise<void> {
  const form = document.querySelector<HTMLFormElement>('#memory-form')!
  const kind = form.querySelector<HTMLSelectElement>('select')!
  const body = form.querySelector<HTMLTextAreaElement>('textarea')!
  const list = document.querySelector<HTMLUListElement>('#memories')!

  function button(title: string, action: () => Promise<void>): HTMLButtonElement {
    const element = document.createElement('button')
    element.type = 'button'
    element.textContent = title
    element.onclick = () => void run(action)
    return element
  }

  async function refresh(): Promise<void> {
    const items = await api<Memory[]>('/api/memories')
    list.replaceChildren()
    if (items.length === 0) {
      const empty = document.createElement('li')
      empty.textContent = '暂无偏好或记忆'
      list.append(empty)
    }
    for (const item of items) {
      const row = document.createElement('li')
      const title = document.createElement('p')
      title.textContent = `${labels[item.kind]} · ${item.status === 'pending' ? '待确认' : '生效中'}`
      const edit = document.createElement('textarea')
      edit.value = item.body
      edit.maxLength = limits[item.kind]
      edit.setAttribute('aria-label', `更正${labels[item.kind]}`)
      const path = `/api/memories/${item.id}`
      row.append(title, edit, button('保存更正', async () => {
        await api(path, json('PATCH', { body: edit.value }))
        await refresh()
      }))
      if (item.status === 'pending') {
        row.append(button('确认', async () => {
          await api(`${path}/confirm`, { method: 'POST' })
          await refresh()
        }))
      }
      row.append(button('删除', async () => {
        await api(path, { method: 'DELETE' })
        await refresh()
      }))
      if (item.source_message_id !== null) {
        const source = document.createElement('blockquote')
        source.hidden = true
        row.append(button('查看来源', async () => {
          const data = await api<{ text: string }>(`${path}/source`)
          source.textContent = data.text
          source.hidden = false
        }), source)
      }
      list.append(row)
    }
  }

  const updateLimit = () => { body.maxLength = limits[kind.value as Kind] }
  kind.onchange = updateLimit
  updateLimit()
  form.onsubmit = event => {
    event.preventDefault()
    void run(async () => {
      await api('/api/memories', json('POST', { kind: kind.value, body: body.value }))
      form.reset()
      updateLimit()
      await refresh()
    })
  }
  document.querySelector<HTMLButtonElement>('#refresh-memories')!.onclick = () => void run(refresh)
  await refresh()
}
