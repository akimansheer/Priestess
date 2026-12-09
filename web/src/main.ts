import './style.css'
import { openChat } from './chat'
import { api } from './api'
import { renderChannels } from './channels'
import { renderMemories } from './memories'
import { renderRoleSettings } from './roleState'
import { renderDiaries } from './diaries'
import { renderProactive } from './proactive'

const status = document.querySelector<HTMLParagraphElement>('#status')!
const account = document.querySelector<HTMLElement>('#account')!
const form = document.querySelector<HTMLFormElement>('#enroll')!
const current = document.querySelector<HTMLParagraphElement>('#current-device')!
const management = document.querySelector<HTMLDialogElement>('#management-drawer')!
const openManagement = document.querySelector<HTMLButtonElement>('#open-management')!
const managementFeedback = document.querySelector<HTMLParagraphElement>('#management-feedback')!
const feedback = document.querySelector<HTMLParagraphElement>('#feedback')!
const list = document.querySelector<HTMLUListElement>('#devices')!

type ActionStatus = 'submitted' | 'executed' | 'expired'

async function control(deviceId: number, name: string, kind: 'show' | 'hide'): Promise<void> {
  const action = await api<{ action_id: number; status: ActionStatus }>(`/api/devices/${deviceId}/actions`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ kind }),
  })
  let state = action.status
  const label = `${name} · ${kind === 'show' ? '登场' : '隐藏'}`
  const result = document.createElement('p')
  document.querySelector('#action-results')!.prepend(result)
  result.textContent = `${label}：已提交`
  while (state === 'submitted') {
    await new Promise(resolve => setTimeout(resolve, 500))
    try {
      state = (await api<{ status: ActionStatus }>(`/api/actions/${action.action_id}`)).status
    } catch (error) {
      result.textContent = `${label}：无法确认执行结果`
      throw error
    }
  }
  result.textContent = `${label}：${state === 'executed' ? '已执行' : '已过期'}`
}

interface Device {
  id: number
  name: string
  is_admin: boolean
}

async function run(action: () => Promise<void>): Promise<void> {
  feedback.textContent = ''
  managementFeedback.textContent = ''
  try {
    await action()
  } catch (error) {
    const target = management.open ? managementFeedback : feedback
    target.textContent = error instanceof Error ? error.message : '操作失败，请重试'
  }
}

openManagement.addEventListener('click', () => {
  management.showModal()
  openManagement.setAttribute('aria-expanded', 'true')
})
management.addEventListener('close', () => {
  openManagement.setAttribute('aria-expanded', String(management.open))
})

function setManagementAccess(isAdmin: boolean): void {
  openManagement.hidden = !isAdmin
  if (!isAdmin && management.open) management.close()
}

async function renderDevices(device: Device): Promise<void> {
  const devices = await api<Device[]>('/api/devices')
  list.replaceChildren()
  for (const item of devices) {
    const row = document.createElement('li')
    row.textContent = item.name
    if (item.id === device.id) {
      row.textContent += '（当前管理设备）'
    }
    for (const [kind, label] of [['show', '登场'], ['hide', '隐藏']] as const) {
      const button = document.createElement('button')
      button.type = 'button'
      button.textContent = label
      button.setAttribute('aria-label', `${label} ${item.name}`)
      button.onclick = () => void run(() => control(item.id, item.name, kind))
      row.append(button)
    }
    if (item.id !== device.id) {
      const button = document.createElement('button')
      button.type = 'button'
      button.textContent = '撤销'
      button.setAttribute('aria-label', `撤销 ${item.name}`)
      button.onclick = () => void run(async () => {
        await api(`/api/devices/${item.id}`, { method: 'DELETE' })
        await renderDevices(device)
      })
      row.append(button)
    }
    list.append(row)
  }
}

async function renderAccount(): Promise<void> {
  account.hidden = false
  const response = await fetch('/api/devices/me', { cache: 'no-store' })
  if (response.status === 401) {
    const setup = await api<{ required: boolean }>('/api/setup')
    form.dataset.endpoint = setup.required ? '/api/setup' : '/api/devices/pair'
    document.querySelector('#enroll-title')!.textContent = setup.required ? '初始化管理设备' : '配对设备'
    document.querySelector('#code-label')!.textContent = setup.required ? '主机启动日志中的引导凭据' : '配对码'
    form.hidden = false
    current.hidden = true
    setManagementAccess(false)
    document.querySelector<HTMLElement>('#chat')!.hidden = true
    document.querySelector<HTMLElement>('#avatar')!.hidden = true
    document.querySelector<HTMLElement>('#diary-panel')!.hidden = true
    return
  }
  if (!response.ok) throw new Error('无法读取当前设备')
  const device: Device = await response.json()
  form.hidden = true
  current.hidden = false
  current.textContent = `当前设备：${device.name}`
  setManagementAccess(device.is_admin)
  if (device.is_admin) {
    await renderDevices(device)
    await run(() => renderChannels(run))
    await run(() => renderMemories(run))
    await run(() => renderRoleSettings(run))
    await run(() => renderProactive(run))
  }
  await run(() => renderDiaries(device.is_admin, run))
  await openChat(device.id, api, () => run(renderAccount))
}

form.onsubmit = (event) => {
  event.preventDefault()
  void run(async () => {
    try {
      await api(form.dataset.endpoint!, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(Object.fromEntries(new FormData(form))),
      })
    } catch (error) {
      await renderAccount()
      throw error
    }
    form.reset()
    await renderAccount()
  })
}

document.querySelector<HTMLButtonElement>('#issue-code')!.onclick = () => void run(async () => {
  const issued = await api<{ code: string; expires_at: number }>('/api/pairing-codes', { method: 'POST' })
  document.querySelector('#pair-code')!.textContent =
    `${issued.code} · ${new Date(issued.expires_at * 1000).toLocaleTimeString()} 到期`
})

async function checkConnection(): Promise<void> {
  try {
    const response = await fetch('/healthz', { cache: 'no-store' })
    if (!response.ok) throw new Error('Health check failed')
    const health = await response.json()
    status.textContent = health.status === 'ok' ? '主机已连接' : '主机未就绪'
  } catch {
    status.textContent = '未能连接主机，请刷新重试'
  }
}

void checkConnection()
void run(renderAccount)
