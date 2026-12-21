// Thin API client for the FastAPI backend: unwraps the {success, data, error, request_id} envelope.

export interface ApiErrorBody {
  code: string
  message: string
  recoverable: boolean
  details: Record<string, unknown>
  request_id: string
}

export class ApiError extends Error {
  code: string
  status: number
  details: Record<string, unknown>
  requestId: string
  constructor(status: number, body: ApiErrorBody) {
    super(body.message)
    this.code = body.code
    this.status = status
    this.details = body.details ?? {}
    this.requestId = body.request_id
  }
}

const BASE = (import.meta.env.VITE_API_BASE as string | undefined) ?? '/api/v1'

/** Selected workspace (Phase 0 scope). Sent as X-Workspace-ID; the server checks every resource against it. */
export const WORKSPACE_KEY = 'add.workspace'
export function currentWorkspaceId(): string {
  try { return localStorage.getItem(WORKSPACE_KEY) || 'ws_default' } catch { return 'ws_default' }
}

type Query = Record<string, string | number | boolean | null | undefined>

function qs(q?: Query): string {
  if (!q) return ''
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== null && v !== '') p.set(k, String(v))
  const s = p.toString()
  return s ? `?${s}` : ''
}

async function request<T>(method: string, path: string, opts: { query?: Query; body?: unknown; form?: FormData } = {}): Promise<T> {
  // X-Requested-With: CSRF guard required by the server for writes when accounts are enabled (Phase 6).
  const init: RequestInit = { method, credentials: 'same-origin', headers: { 'X-Workspace-ID': currentWorkspaceId(), 'X-Requested-With': 'add-ui' } }
  if (opts.form) init.body = opts.form
  else if (opts.body !== undefined) {
    init.body = JSON.stringify(opts.body)
    ;(init.headers as Record<string, string>)['Content-Type'] = 'application/json'
  }
  let res: Response
  try {
    res = await fetch(`${BASE}${path}${qs(opts.query)}`, init)
  } catch {
    throw new ApiError(0, { code: 'NETWORK_ERROR', message: '無法連線到後端 API，請確認後端服務已啟動。', recoverable: true, details: {}, request_id: '' })
  }
  let json: { success: boolean; data: T; error: ApiErrorBody | null } | null = null
  try {
    json = await res.json()
  } catch {
    throw new ApiError(res.status, { code: `HTTP_${res.status}`, message: `伺服器回應無法解析（HTTP ${res.status}）`, recoverable: true, details: {}, request_id: '' })
  }
  if (res.status === 401 && json?.error?.code === 'AUTH_REQUIRED') window.dispatchEvent(new CustomEvent('add:auth-required'))
  if (!res.ok || !json?.success) {
    throw new ApiError(res.status, json?.error ?? { code: `HTTP_${res.status}`, message: 'Request failed', recoverable: true, details: {}, request_id: '' })
  }
  return json.data
}

export const api = {
  get: <T>(path: string, query?: Query) => request<T>('GET', path, { query }),
  post: <T>(path: string, body?: unknown, query?: Query) => request<T>('POST', path, { body, query }),
  patch: <T>(path: string, body?: unknown) => request<T>('PATCH', path, { body }),
  put: <T>(path: string, body?: unknown) => request<T>('PUT', path, { body }),
  del: <T>(path: string, query?: Query) => request<T>('DELETE', path, { query }),
  upload: <T>(path: string, form: FormData) => request<T>('POST', path, { form }),
  /** For links and EventSource, which cannot send headers: the workspace goes in the query string. */
  url: (path: string, query?: Query) => `${BASE}${path}${qs({ ...(query ?? {}), workspace_id: currentWorkspaceId() })}`,
}
