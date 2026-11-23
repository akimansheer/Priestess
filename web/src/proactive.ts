import { api } from './api'

interface Settings {
  enabled: boolean
  target_device_id: number | null
  quiet_start: string | null
  quiet_end: string | null
  daily_limit: number
  cooldown_minutes: number
}

interface Note {
  id: number
  body: string
  due_at: number
}

function json(method: string, body: object): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
}

export async function renderProactive(run: (action: () => Promise<void>) => Promise<void>): Promise<void> {
  const form = document.querySelector<HTMLFormElement>('#proactive-settings')!
  const note = document.querySelector<HTMLFormElement>('#proactive-note')!
  const target = form.querySelector<HTMLSelectElement>('select')!
  const enabled = form.querySelector<HTMLInputElement>('[name=enabled]')!
  const list = document.querySelector<HTMLUListElement>('#proactive-notes')!
  const feedback = document.querySelector<HTMLParagraphElement>('#proactive-feedback')!
  const [settings, devices, role] = await Promise.all([
    api<Settings>('/api/proactive/settings'),
    api<{ id: number; name: string }[]>('/api/devices'),
    api<{ timezone: string }>('/api/role-state'),
  ])
  target.replaceChildren(new Option('请选择终端', ''), ...devices.map(device => new Option(device.name, String(device.id))))
  target.value = devices.some(device => device.id === settings.target_device_id) ? String(settings.target_device_id) : ''
  enabled.checked = settings.enabled
  for (const field of ['quiet_start', 'quiet_end', 'daily_limit', 'cooldown_minutes'] as const) {
    const control = form.elements.namedItem(field) as HTMLInputElement
    control.value = String(settings[field] ?? '')
  }

  async function refreshNotes(): Promise<void> {
    const notes = await api<Note[]>('/api/proactive/notes')
    list.replaceChildren()
    if (!notes.length) {
      const empty = document.createElement('li')
      empty.textContent = '暂无未处理便条'
      list.append(empty)
    }
    const format = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short', timeZone: role.timezone })
    for (const entry of notes) {
      const row = document.createElement('li')
      row.textContent = `${entry.body} · ${format.format(entry.due_at * 1000)}`
      const remove = document.createElement('button')
      remove.type = 'button'
      remove.textContent = '删除'
      remove.onclick = () => void run(async () => {
        await api(`/api/proactive/notes/${entry.id}`, { method: 'DELETE' })
        await refreshNotes()
      })
      row.append(remove)
      list.append(row)
    }
  }

  form.onsubmit = event => {
    event.preventDefault()
    feedback.textContent = ''
    void run(async () => {
      const data = new FormData(form)
      const start = data.get('quiet_start') as string
      const end = data.get('quiet_end') as string
      if (Boolean(start) !== Boolean(end) || (start && start === end)) {
        throw new Error('静默开始与结束须一同留空或设为不同时间')
      }
      if (enabled.checked && !target.value) throw new Error('启用前请选择目标终端')
      await api('/api/proactive/settings', json('PUT', {
        enabled: enabled.checked, target_device_id: target.value ? Number(target.value) : null,
        quiet_start: start || null, quiet_end: end || null,
        daily_limit: Number(data.get('daily_limit')), cooldown_minutes: Number(data.get('cooldown_minutes')),
      }))
      feedback.textContent = '主动搭话设置已保存'
    })
  }
  note.onsubmit = event => {
    event.preventDefault()
    feedback.textContent = ''
    void run(async () => {
      const data = new FormData(note)
      await api('/api/proactive/notes', json('POST', {
        body: data.get('body'), due_in_minutes: Number(data.get('due_in_minutes')),
      }))
      note.reset()
      feedback.textContent = '便条已保存'
      await refreshNotes()
    })
  }
  document.querySelector<HTMLButtonElement>('#refresh-proactive-notes')!.onclick = () => void run(refreshNotes)
  await refreshNotes()
}
