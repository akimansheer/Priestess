export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly retryAfter: string | null) {
    super(message)
  }
}

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(path, { cache: 'no-store', ...options })
  if (response.status === 204) return undefined as T
  const data = await response.json()
  if (!response.ok) {
    throw new ApiError(
      typeof data.detail === 'string' ? data.detail : '请检查输入后重试',
      response.status, response.headers.get('Retry-After'),
    )
  }
  return data
}
