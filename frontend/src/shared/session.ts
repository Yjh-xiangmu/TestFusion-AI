import { shallowRef } from 'vue'

export interface Account {
  id: number
  username: string
  email: string
  roles: ('member' | 'admin')[]
  created_at: string
}

interface AuthenticatedAccount extends Account {
  csrf_token: string
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public requestId?: string,
    public code?: string,
  ) {
    super(message)
  }
}

export const account = shallowRef<AuthenticatedAccount | null>(null)

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  headers.set('Accept', 'application/json')
  if (init.body) headers.set('Content-Type', 'application/json')
  let response: Response

  try {
    response = await fetch(`/api/v1${path}`, {
      ...init,
      headers,
      credentials: 'same-origin',
      signal: init.signal ?? AbortSignal.timeout(12_000),
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'TimeoutError') {
      throw new ApiError(0, '服务响应超时，请稍后重试。')
    }
    throw new ApiError(0, '无法连接服务，请检查平台是否已启动。')
  }

  if (response.status === 204) return undefined as T
  const body = await response.json().catch(() => null)
  if (!response.ok || !body || typeof body !== 'object') {
    throw new ApiError(
      response.status,
      typeof body?.message === 'string' ? body.message : '服务暂时不可用，请稍后重试。',
      typeof body?.request_id === 'string' ? body.request_id : undefined,
      typeof body?.code === 'string' ? body.code : undefined,
    )
  }
  return body as T
}

export function describeError(error: unknown): string {
  if (!(error instanceof ApiError)) return '请求失败，请稍后重试。'
  return error.requestId ? `${error.message}（请求编号 ${error.requestId}）` : error.message
}

export async function refreshAccount(): Promise<AuthenticatedAccount | null> {
  try {
    account.value = await request<AuthenticatedAccount>('/me')
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 401) throw error
    account.value = null
  }
  return account.value
}

export async function signIn(identifier: string, password: string): Promise<void> {
  account.value = await request<AuthenticatedAccount>('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ identifier, password }),
  })
}

export async function register(username: string, email: string, password: string): Promise<void> {
  await request<Account>('/auth/register', {
    method: 'POST',
    body: JSON.stringify({ username, email, password }),
  })
}

export async function signOut(): Promise<void> {
  // Both entrances share the browser's host cookie. Read the CSRF token for its current session.
  const current = await refreshAccount()
  await request<void>('/auth/logout', {
    method: 'POST',
    headers: current ? { 'X-CSRF-Token': current.csrf_token } : undefined,
  })
  account.value = null
}
