interface Submission {
  conversation_id: number
  client_message_id: string
  text: string
}

interface HistoryEntry {
  message_id: number
  text: string
  status: string
}

type ApiRequest = <T>(path: string, options?: RequestInit) => Promise<T>

export async function openChat(deviceId: number, api: ApiRequest): Promise<void> {
  const chat = document.querySelector<HTMLElement>('#chat')!
  const form = document.querySelector<HTMLFormElement>('#message-form')!
  const input = document.querySelector<HTMLTextAreaElement>('#message-text')!
  const send = document.querySelector<HTMLButtonElement>('#send-message')!
  const refresh = document.querySelector<HTMLButtonElement>('#refresh-history')!
  const list = document.querySelector<HTMLOListElement>('#history')!
  const feedback = document.querySelector<HTMLParagraphElement>('#message-feedback')!
  const { conversation_id } = await api<{ conversation_id: number }>(
    '/api/conversations/default', { method: 'POST' },
  )
  const storageKey = `priestess:submission:${deviceId}:${conversation_id}`
  const saved = sessionStorage.getItem(storageKey)
  let pending: Submission | null = saved ? JSON.parse(saved) : null

  async function renderHistory(): Promise<void> {
    const { messages } = await api<{ messages: HistoryEntry[] }>(
      `/api/conversations/${conversation_id}/history`,
    )
    list.replaceChildren()
    for (const message of messages) {
      const row = document.createElement('li')
      row.dataset.messageId = String(message.message_id)
      const text = document.createElement('p')
      text.textContent = message.text
      const label = document.createElement('small')
      label.textContent = message.status === 'pending' ? '待处理' : message.status
      row.append(text, label)
      list.append(row)
    }
  }

  if (pending) input.value = pending.text
  input.readOnly = Boolean(pending)
  send.textContent = pending ? '重试发送' : '发送'
  chat.hidden = false

  refresh.onclick = async () => {
    try {
      await renderHistory()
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
      feedback.textContent = pending ? `可重试发送。 ${String(error)}` : `请刷新记录。 ${String(error)}`
    } finally {
      send.disabled = false
      refresh.disabled = false
      input.readOnly = Boolean(pending)
      send.textContent = pending ? '重试发送' : '发送'
    }
  }
  await renderHistory()
}
