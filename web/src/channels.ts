import { api } from './api'

interface Binding {
  id: number
  channel: string
  bot_account_id: string
  sender_ref: string
  revoked_at: number | null
}

const labels: Record<string, string> = { qq: 'QQ', wechat: '微信', webhook: '测试渠道' }

interface UnconfirmedDelivery {
  id: number
  channel: string
  external_message_id: string
}

export async function renderChannels(run: (action: () => Promise<void>) => Promise<void>): Promise<void> {
  const list = document.querySelector<HTMLUListElement>('#channel-bindings')!
  const channel = document.querySelector<HTMLSelectElement>('#binding-channel')!
  const code = document.querySelector<HTMLParagraphElement>('#channel-code')!
  const pending = document.querySelector<HTMLUListElement>('#unknown-deliveries')!

  async function renderBindings(): Promise<void> {
    const bindings = await api<Binding[]>('/api/channels/bindings')
    list.replaceChildren()
    for (const binding of bindings) {
      const row = document.createElement('li')
      row.textContent = `${labels[binding.channel] ?? binding.channel} · ${binding.sender_ref} · ${binding.bot_account_id} · ${binding.revoked_at === null ? '已绑定' : '已解绑'}`
      if (binding.revoked_at === null) {
        const button = document.createElement('button')
        button.type = 'button'
        button.textContent = '解绑'
        button.onclick = () => void run(async () => {
          await api(`/api/channels/bindings/${binding.id}`, { method: 'DELETE' })
          await renderBindings()
        })
        row.append(button)
      }
      list.append(row)
    }
    if (!bindings.length) {
      const empty = document.createElement('li')
      empty.textContent = '暂无绑定'
      list.append(empty)
    }
  }

  async function renderDeliveries(): Promise<void> {
    const deliveries = await api<UnconfirmedDelivery[]>('/api/channels/deliveries')
    pending.replaceChildren()
    if (!deliveries.length) {
      const empty = document.createElement('li')
      empty.textContent = '暂无待确认投递'
      pending.append(empty)
      return
    }
    for (const delivery of deliveries) {
      const row = document.createElement('li')
      row.textContent = `${labels[delivery.channel] ?? delivery.channel} · ${delivery.external_message_id}`
      for (const [status, title] of [['sent', '确认已发'], ['failed', '确认未发']] as const) {
        const button = document.createElement('button')
        button.type = 'button'
        button.textContent = title
        button.onclick = () => void run(async () => {
          await api(`/api/channels/deliveries/${delivery.id}/resolve`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ status }),
          })
          await renderDeliveries()
        })
        row.append(button)
      }
      pending.append(row)
    }
  }

  document.querySelector<HTMLButtonElement>('#issue-channel-code')!.onclick = () => void run(async () => {
    const selected = channel.value
    const issued = await api<{ code: string; expires_at: number }>('/api/channels/binding-codes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ channel: selected }),
    })
    code.textContent = `${labels[selected]} · /绑定 ${issued.code} · ${new Date(issued.expires_at * 1000).toLocaleTimeString()} 到期`
  })
  async function refresh(): Promise<void> {
    await Promise.all([renderBindings(), renderDeliveries()])
  }
  document.querySelector<HTMLButtonElement>('#refresh-channel-bindings')!.onclick = () => void run(refresh)
  await refresh()
}
