import './style.css'

const status = document.querySelector<HTMLParagraphElement>('#status')!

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
