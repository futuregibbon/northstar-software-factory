export interface Session {
  user_id: string
  tenant_id: string
  role: 'viewer' | 'operator'
  csrf_token: string
}

function isSession(value: unknown): value is Session {
  if (!value || typeof value !== 'object') return false
  const record = value as Record<string, unknown>
  return typeof record.user_id === 'string' && record.user_id.length > 0
    && typeof record.tenant_id === 'string' && record.tenant_id.length > 0
    && (record.role === 'viewer' || record.role === 'operator')
    && typeof record.csrf_token === 'string' && /^[A-Za-z0-9_-]{43}$/.test(record.csrf_token)
}

function authRequest(path: string, options: RequestInit = {}, signal?: AbortSignal) {
  const timeout = AbortSignal.timeout(10_000)
  return fetch('/api/auth/' + path, {
    credentials: 'same-origin', redirect: 'error', cache: 'no-store', ...options,
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  })
}

export async function getSession(signal?: AbortSignal): Promise<Session | null> {
  const response = await authRequest('session', {}, signal)
  if (response.status === 401) return null
  if (!response.ok) throw new Error('Session unavailable')
  const session: unknown = await response.json()
  if (!isSession(session)) throw new Error('Invalid session response')
  return session
}

export async function signIn(login: string, password: string): Promise<Session> {
  const response = await authRequest('login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Northstar-Login': '1' },
    body: JSON.stringify({ login, password }),
  })
  if (response.status !== 204) throw new Error('Sign-in failed')
  const session = await getSession()
  if (!session) throw new Error('Sign-in failed')
  return session
}

export async function signOut(csrfToken: string): Promise<void> {
  const response = await authRequest('logout', {
    method: 'POST', headers: { 'X-CSRF-Token': csrfToken },
  })
  if (response.status !== 204 && response.status !== 401) throw new Error('Sign-out failed')
}
