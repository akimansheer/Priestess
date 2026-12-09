import { ApiError } from './api'
import { roleStateText, showRoleExpression, type RoleState } from './roleState'
import { retryRoleArtwork } from './roleArtwork'

interface Submission {
  conversation_id: number
  client_message_id: string
  text: string
}

interface HistoryEntry {
  message_id: number
  text: string
  status: string
  role: 'user' | 'assistant'
  reply_to_message_id: number | null
  failure_code: string | null
  source: string
}

type ApiRequest = <T>(path: string, options?: RequestInit) => Promise<T>

interface DeviceAction {
  action_id: number
}

interface Snapshot {
  messages: HistoryEntry[]
  event_cursor: number
  avatar_visible: boolean
  avatar_action_id: number
  actions: DeviceAction[]
  role_state: RoleState
}

let activeChat = 0
let activeStream: EventSource | undefined
let chatLifecycle: AbortController | undefined

export async function openChat(
  deviceId: number, api: ApiRequest, onRevoked: () => Promise<void>,
): Promise<void> {
  activeStream?.close()
  chatLifecycle?.abort()
  const lifecycle = chatLifecycle = new AbortController()
  const chatId = ++activeChat
  const chat = document.querySelector<HTMLElement>('#chat')!
  const form = document.querySelector<HTMLFormElement>('#message-form')!
  const input = document.querySelector<HTMLTextAreaElement>('#message-text')!
  const send = document.querySelector<HTMLButtonElement>('#send-message')!
  const refresh = document.querySelector<HTMLButtonElement>('#refresh-history')!
  const list = document.querySelector<HTMLOListElement>('#history')!
  const feedback = document.querySelector<HTMLParagraphElement>('#message-feedback')!
  const syncStatus = document.querySelector<HTMLParagraphElement>('#sync-status')!
  const avatar = document.querySelector<HTMLElement>('#avatar')!
  const expression = document.querySelector<HTMLElement>('#role-expression')!
  const roleStatus = document.querySelector<HTMLParagraphElement>('#role-state')!
  roleStatus.textContent = ''
  const { conversation_id } = await api<{ conversation_id: number }>(
    '/api/conversations/default', { method: 'POST' },
  )
  const storageKey = `priestess:submission:${deviceId}:${conversation_id}`
  const saved = sessionStorage.getItem(storageKey)
  let pending: Submission | null = saved ? JSON.parse(saved) : null
  let refreshTimer: ReturnType<typeof setTimeout> | undefined
  let revision = 0
  let stream: EventSource | undefined
  let recoveryTimer: ReturnType<typeof setTimeout> | undefined
  let recovering = false
  let lastApplied = 0
  let actionQueue = Promise.resolve()
  let displayedState: RoleState | undefined
  let waitingForReply = false
  let roleExpiry: ReturnType<typeof setTimeout> | undefined

  function renderExpression(): void {
    showRoleExpression(expression, displayedState?.mood ?? 'calm', waitingForReply)
  }

  function showRoleState(state: RoleState): void {
    if (chatId !== activeChat || lifecycle.signal.aborted) return
    if (displayedState && (state.revision < displayedState.revision ||
      (state.revision === displayedState.revision && state.observed_at <= displayedState.observed_at))) return
    displayedState = state
    roleStatus.textContent = roleStateText(state)
    renderExpression()
    clearTimeout(roleExpiry)
    if (state.mood_until != null) {
      roleExpiry = setTimeout(refreshRoleState, Math.max(250, state.mood_until * 1000 - state.observed_at))
    }
  }

  function refreshRoleState(): void {
    if (lifecycle.signal.aborted || !navigator.onLine || document.visibilityState !== 'visible') return
    void api<RoleState>('/api/role-state', {
      signal: AbortSignal.any([lifecycle.signal, AbortSignal.timeout(4000)]),
    }).then(showRoleState).catch(() => {})
  }

  function applyAction(action: DeviceAction): void {
    actionQueue = actionQueue.then(async () => {
      if (chatId !== activeChat || action.action_id <= lastApplied) return
      const result = await api<{ apply: boolean; avatar_visible?: boolean }>(
        `/api/actions/${action.action_id}/ack`, { method: 'POST' },
      )
      if (!result.apply || chatId !== activeChat || action.action_id < lastApplied) return
      lastApplied = action.action_id
      avatar.getAnimations().forEach(animation => animation.cancel())
      avatar.hidden = !result.avatar_visible
      if (!avatar.hidden && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
        avatar.animate([{ opacity: 0, transform: 'translateY(6px)' }, { opacity: 1 }], {
          duration: 450,
        })
      }
    }).catch(() => refreshFromEvents())
  }

  async function renderHistory(): Promise<number> {
    const requestId = ++revision
    const { messages, event_cursor, avatar_visible, avatar_action_id, actions, role_state } = await api<Snapshot>(
      `/api/conversations/${conversation_id}/history`, { signal: AbortSignal.timeout(8000) },
    )
    if (chatId !== activeChat || requestId !== revision) return event_cursor
    waitingForReply = messages.some(message =>
      message.role === 'user' && (message.status === 'pending' || message.status === 'running'),
    )
    showRoleState(role_state)
    renderExpression()
    if (avatar_action_id >= lastApplied) {
      lastApplied = avatar_action_id
      avatar.hidden = !avatar_visible
    }
    actions.forEach(applyAction)
    list.replaceChildren()
    for (const message of messages) {
      const row = document.createElement('li')
      row.dataset.messageId = String(message.message_id)
      row.dataset.role = message.role
      if (message.reply_to_message_id !== null) {
        row.dataset.replyTo = String(message.reply_to_message_id)
      }
      const text = document.createElement('p')
      text.textContent = message.text
      const label = document.createElement('small')
      const state: Record<string, string> = {
        pending: '待处理', running: '正在回复', failed: '回复失败', completed: '已回复',
      }
      label.textContent = message.role === 'assistant' ? 'Priestess' : `你 · ${state[message.status] ?? message.status}`
      if (message.role === 'assistant' && message.source === 'proactive') {
        label.textContent += ' · 主动搭话'
      }
      row.append(text, label)
      if (message.failure_code === 'context_too_long') {
        const hint = document.createElement('p')
        hint.textContent = '这条消息超出上下文预算，请缩短后重新发送。'
        row.append(hint)
      } else if (message.status === 'failed') {
        const retry = document.createElement('button')
        retry.type = 'button'
        retry.textContent = '重试回复'
        retry.onclick = async () => {
          retry.disabled = true
          try {
            await api(`/api/messages/${message.message_id}/retry`, { method: 'POST' })
            await renderHistory()
          } catch (error) {
            feedback.textContent = String(error)
          } finally {
            retry.disabled = false
          }
        }
        row.append(retry)
      }
      list.append(row)
    }
    return event_cursor
  }

  function refreshFromEvents(): void {
    if (refreshTimer !== undefined) return
    refreshTimer = setTimeout(() => {
      refreshTimer = undefined
      if (chatId !== activeChat || chat.hidden) return
      void renderHistory().catch(() => {
        if (chatId === activeChat && !chat.hidden) refreshFromEvents()
      })
    }, 250)
  }

  function revoked(): void {
    stream?.close()
    stream = undefined
    clearTimeout(refreshTimer)
    clearTimeout(recoveryTimer)
    lifecycle.abort()
    activeChat++
    chat.hidden = true
    avatar.hidden = true
    list.replaceChildren()
    input.value = ''
    sessionStorage.removeItem(storageKey)
    void onRevoked()
  }

  async function connectFromSnapshot(): Promise<void> {
    syncStatus.textContent = '正在连接同步…'
    const cursor = await renderHistory()
    if (chatId !== activeChat) return
    stream?.close()
    const source = new EventSource(`/api/events?after=${cursor}`)
    stream = activeStream = source
    source.onopen = () => {
      if (source !== stream) return
      clearTimeout(recoveryTimer)
      syncStatus.textContent = '实时同步已连接'
      retryRoleArtwork(expression)
    }
    source.onerror = () => {
      if (source !== stream) return
      syncStatus.textContent = '同步连接已中断'
      scheduleRecovery()
    }
    for (const kind of ['message.created', 'reply.started', 'reply.completed', 'reply.failed', 'reply.queued',
      'role_state.changed']) {
      source.addEventListener(kind, refreshFromEvents)
    }
    source.addEventListener('device.action', event => applyAction(JSON.parse(event.data)))
    source.addEventListener('device.revoked', revoked)
    source.addEventListener('stream.reset', () => {
      source.close()
      void recover()
    })
  }

  function scheduleRecovery(): void {
    clearTimeout(recoveryTimer)
    if (!lifecycle.signal.aborted && navigator.onLine) {
      recoveryTimer = setTimeout(() => void recover(), 3000)
    }
  }

  async function recover(): Promise<void> {
    if (lifecycle.signal.aborted || recovering || !navigator.onLine) return
    clearTimeout(recoveryTimer)
    recovering = true
    try {
      await connectFromSnapshot()
      scheduleRecovery()
    } catch {
      if (lifecycle.signal.aborted) return
      syncStatus.textContent = '同步连接已中断，正在重试…'
      const device = await fetch('/api/devices/me', {
        cache: 'no-store', signal: AbortSignal.timeout(4000),
      }).catch(() => undefined)
      if (lifecycle.signal.aborted) return
      if (device?.status === 401) revoked()
      else scheduleRecovery()
    } finally {
      recovering = false
    }
  }

  const listener = { signal: lifecycle.signal }
  const roleTimer = setInterval(refreshRoleState, 30000)
  lifecycle.signal.addEventListener('abort', () => {
    clearInterval(roleTimer)
    clearTimeout(roleExpiry)
  }, { once: true })
  window.addEventListener('offline', () => {
    clearTimeout(recoveryTimer)
    stream?.close()
    stream = undefined
    syncStatus.textContent = '网络已断开，等待恢复…'
  }, listener)
  window.addEventListener('online', () => void recover(), listener)
  window.addEventListener('pageshow', event => {
    if (event.persisted) void recover()
  }, listener)
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') void recover()
  }, listener)

  if (pending) input.value = pending.text
  input.readOnly = Boolean(pending)
  send.textContent = pending ? '重试发送' : '发送'

  refresh.onclick = async () => {
    try {
      if (!stream || stream.readyState === EventSource.CLOSED) await recover()
      else await renderHistory()
      feedback.textContent = ''
    } catch (error) {
      feedback.textContent = String(error)
    }
  }

  form.onsubmit = async (event) => {
    event.preventDefault()
    if (send.disabled) return
    const text = input.value.trim()
    if (!text) {
      feedback.textContent = '请输入消息'
      return
    }
    const submission = pending ?? {
      conversation_id,
      client_message_id: Array.from(crypto.getRandomValues(new Uint8Array(16)), byte =>
        byte.toString(16).padStart(2, '0'),
      ).join(''),
      text,
    }
    send.disabled = true
    input.readOnly = true
    refresh.disabled = true
    feedback.textContent = '正在保存…'
    try {
      sessionStorage.setItem(storageKey, JSON.stringify(submission))
      pending = submission
      await api('/api/messages', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(submission),
      })
      pending = null
      sessionStorage.removeItem(storageKey)
      input.value = ''
      feedback.textContent = '消息已保存'
      await renderHistory()
    } catch (error) {
      if (error instanceof ApiError && error.status === 429) {
        feedback.textContent = error.retryAfter ? `发送过于频繁，请在 ${error.retryAfter} 秒后重试。` : error.message
      } else if (pending && error instanceof ApiError && error.status >= 400 && error.status < 500
                 && error.status !== 408) {
        pending = null
        sessionStorage.removeItem(storageKey)
        feedback.textContent = error.message
      } else {
        feedback.textContent = pending ? `可重试发送。 ${String(error)}` : `请刷新记录。 ${String(error)}`
      }
    } finally {
      send.disabled = false
      refresh.disabled = false
      input.readOnly = Boolean(pending)
      send.textContent = pending ? '重试发送' : '发送'
    }
  }
  await recover()
  if (chatId === activeChat && !lifecycle.signal.aborted) chat.hidden = false
}
