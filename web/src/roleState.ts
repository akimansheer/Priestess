import { api } from './api'
import { showRoleArtwork } from './roleArtwork'

const moods = { calm: '平静', happy: '愉快', quiet: '安静', tired: '疲倦' }

export interface RoleState {
  mood: keyof typeof moods
  mood_until?: number | null
  timezone: string
  rest_start: string | null
  rest_end: string | null
  resting: boolean
  local_date: string
  local_time: string
  revision: number
  observed_at: number
}

export function showRoleExpression(element: HTMLElement, mood: RoleState['mood'], waiting = false): void {
  element.dataset.mood = mood
  if (waiting) element.dataset.interaction = 'waiting'
  else delete element.dataset.interaction
  element.setAttribute('aria-label', `${waiting ? '等待' : moods[mood]}表情`)
  void showRoleArtwork(element, `${mood}.${waiting ? 'waiting' : 'idle'}`)
}

export function roleStateText(state: RoleState): string {
  const schedule = state.rest_start === null ? '未设置作息' : state.resting ? '休息中' : '活动中'
  return `心情 ${moods[state.mood]} · ${schedule} · ${state.local_date} ${state.local_time}（${state.timezone}）`
}

export async function renderRoleSettings(run: (action: () => Promise<void>) => Promise<void>): Promise<void> {
  const form = document.querySelector<HTMLFormElement>('#role-settings')!
  const mood = form.querySelector<HTMLSelectElement>('[name=mood]')!
  const timezone = form.querySelector<HTMLInputElement>('[name=timezone]')!
  const start = form.querySelector<HTMLInputElement>('[name=rest_start]')!
  const end = form.querySelector<HTMLInputElement>('[name=rest_end]')!
  const feedback = document.querySelector<HTMLParagraphElement>('#role-settings-feedback')!
  const state = await api<RoleState>('/api/role-state')
  mood.value = state.mood
  timezone.value = state.timezone
  start.value = state.rest_start ?? ''
  end.value = state.rest_end ?? ''
  feedback.textContent = ''
  form.onsubmit = event => {
    event.preventDefault()
    feedback.textContent = ''
    void run(async () => {
      if (Boolean(start.value) !== Boolean(end.value)) throw new Error('请同时填写两项休息时间，或同时留空')
      if (start.value && start.value === end.value) throw new Error('休息开始与结束时间须不同')
      const saved = await api<RoleState>('/api/role-state', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          mood: mood.value, timezone: timezone.value,
          rest_start: start.value || null, rest_end: end.value || null,
        }),
      })
      timezone.value = saved.timezone
      feedback.textContent = '已保存'
    })
  }
}
