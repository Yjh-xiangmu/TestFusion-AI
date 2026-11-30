import { account, ApiError, request } from './shared/session'

export type JsonScalar = null | boolean | number | string
export type JsonValue = JsonScalar | JsonValue[] | { [key: string]: JsonValue }
export type Operator = 'eq' | 'ne' | 'lte' | 'contains'
export type Assertion =
  | { kind: 'status'; expected: number; operator?: 'eq' | 'ne' }
  | { kind: 'json_field'; field: string; expected: JsonValue; operator?: Operator }
  | { kind: 'duration'; expected: number }
  | { kind: 'text'; expected: string }
export type Outcome = 'completed' | 'passed' | 'failed' | 'error'
export type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE' | 'HEAD' | 'OPTIONS'
export type BodyMode = 'none' | 'json' | 'form' | 'multipart' | 'raw'
export type Pair = { name: string; value: string }
export type Auth =
  | { kind: 'none' }
  | { kind: 'bearer'; token: string }
  | { kind: 'basic'; username: string; password: string }
  | { kind: 'api_key'; name: string; value: string }
export type Extraction = { name: string; source: 'json' | 'header'; field: string; secret: boolean }

export interface RunResult {
  status: Outcome
  status_code: number | null
  duration_ms: number
  content_type: string | null
  body: string
  body_truncated: boolean
  error: string | null
  assertions: { kind: Assertion['kind']; field?: string | null; expected: JsonValue; actual: JsonValue; passed: boolean; message: string }[]
  response_headers?: Pair[]
  response_bytes?: number | null
  actual_request?: { method: string; url: string; headers: Pair[]; body: string } | null
  extracted?: Record<string, JsonValue>
  variables_used?: { name: string; source: string; secret: boolean }[]
}

export interface WorkspaceRequest {
  target_id: string
  origin?: string | null
  method: Method
  path: string
  query: Pair[]
  headers: Pair[]
  cookies?: Pair[]
  auth?: Auth
  body_mode?: BodyMode
  json_body: JsonValue
  form_body?: Pair[]
  files?: { name: string; filename: string; content_base64: string }[]
  raw_body?: string
  raw_content_type?: 'text/plain' | 'application/xml' | 'application/octet-stream'
  timeout_ms?: number
  assertions: Assertion[]
  extract?: Extraction[]
}

export interface ApiCase {
  id: number
  name: string
  request: WorkspaceRequest
  analysis?: InterfaceEvidence | null
  collection_id: number | null
  folder_id: number | null
  last_run_at: string | null
  last_status: Outcome | null
}

export interface ScenarioStep {
  case_id: number
  extract?: Record<string, string>
  extract_headers?: Record<string, string>
  extraction_rules?: Extraction[]
}

export type Scenario = { id: number; name: string; steps: ScenarioStep[]; failure_policy: 'stop' | 'continue' }
export type RunStep = { case_id: number | null; name: string; result: RunResult }
export type RunRecord = {
  id: number; case_id: number | null; scenario_id: number | null; name: string
  created_at: string; status: Outcome; steps: RunStep[]; environment_name?: string | null
}
export type Workspace = { cases: ApiCase[]; scenarios: Scenario[]; runs: RunRecord[] }
export type Target = { id: string; name: string; origin: string; routes: { method: Method; path: string }[] }
export type Collection = { id: number; name: string }
export type Folder = { id: number; name: string; collection_id: number }
export type SavedVariable = { name: string; secret: boolean; value: JsonScalar; configured: boolean }
export type Environment = { id: number; name: string; target_id: string; authorized: boolean; variables: SavedVariable[] }
export type Dataset = { id: number; name: string; row_count: number; columns: string[] }
export type DataRow = Record<string, JsonScalar>
export type Library = {
  targets: Target[]; environments: Environment[]; variables: SavedVariable[]
  collections: Collection[]; folders: Folder[]; datasets: Dataset[]
  public_read_enabled: boolean
}
export type JobStatus = Outcome | 'queued' | 'running' | 'cancelled' | 'timed_out'
export type Job = {
  id: number; name: string; status: JobStatus; cancel_requested: boolean
  environment_name: string | null; dataset_name: string | null; total: number; finished_steps: number
  counts: Partial<Record<Outcome, number>>; created_at: string; started_at: string | null
  finished_at: string | null; message: string | null
}
export type JobStep = RunStep & { row_number: number; step_number: number; created_at: string }
export type JobReport = { job: Job; steps: JobStep[] }
export type BugDraft = { id: number; title: string; source: string; created_at: string; result: RunResult }
export type FieldDescription = {
  name: string; location: 'path' | 'query' | 'header' | 'body' | 'form'; kind: string; required: boolean | null
  minimum?: number; maximum?: number; min_length?: number; max_length?: number; enum_count?: number
}
export type InterfaceEvidence = { source: 'observed' | 'openapi'; status_codes: number[]; fields?: FieldDescription[]; auth_declared?: boolean }
export type ImportDraft = {
  name: string; request: WorkspaceRequest; warnings: string[]; analysis?: InterfaceEvidence | null
  purpose?: string; category?: string
  changes?: { location: 'query' | 'body' | 'form'; field: string; action: 'omit' | 'set' }[]
  omit_auth?: boolean
}
export type ImportFormat = 'browser' | 'curl' | 'openapi' | 'postman'

export function detectImportFormat(source: string): ImportFormat {
  const input = source.trim()
  if (/^curl(?:\.exe)?\s/i.test(input)) return 'curl'
  if (input.startsWith('{')) {
    try {
      const doc = JSON.parse(input)
      if (doc && typeof doc === 'object' && 'paths' in doc && ('openapi' in doc || 'swagger' in doc)) return 'openapi'
      if (doc && typeof doc === 'object' && 'info' in doc && 'item' in doc) return 'postman'
    } catch { return 'browser' }
  }
  return 'browser'
}

export function parseRequestAddress(value: string) {
  const input = value.trim()
  const absolute = /^(https?):\/\/([^/?#]+)(.*)$/i.exec(input)
  let origin: string | null = null
  const remainder = absolute ? absolute[3] : input
  if (absolute) {
    const authority = /^([A-Za-z0-9.-]+)(?::([0-9]{1,5}))?$/.exec(absolute[2])
    if (!authority) throw new Error('请输入 HTTP 或 HTTPS 地址，鉴权信息可在「鉴权」中设置。')
    const scheme = absolute[1].toLowerCase()
    const port = authority[2] ? Number(authority[2]) : null
    if (port !== null && (port < 1 || port > 65535)) throw new Error('URL 的端口需在 1 至 65535 之间。')
    const suffix = port === null || port === (scheme === 'https' ? 443 : 80) ? '' : ':' + port
    origin = scheme + '://' + authority[1].toLowerCase() + suffix
    if (origin.length > 240) throw new Error('URL 的目标地址过长。')
  } else if (!input.startsWith('/') || input.startsWith('//')) {
    throw new Error('请输入完整 HTTP(S) URL，或以 / 开头的接口路径。')
  }

  const fragment = remainder.indexOf('#')
  const resource = fragment < 0 ? remainder : remainder.slice(0, fragment)
  const marker = resource.indexOf('?')
  const rawPath = (marker < 0 ? resource : resource.slice(0, marker)) || '/'
  const path = rawPath.replace(/%([0-9a-fA-F]{2})/g, (encoded, value: string) => {
    const character = String.fromCharCode(Number.parseInt(value, 16))
    return /[A-Za-z0-9_.~-]/.test(character) ? character : encoded
  })
  const concrete = path.replace(/\{\{[A-Za-z_][A-Za-z0-9_]{0,31}\}\}/g, 'variable')
  if (path.length > 512 || !/^\/(?:[A-Za-z0-9_.~-]{1,128}\/)*[A-Za-z0-9_.~-]{0,128}$/.test(concrete) ||
      concrete.split('/').some(part => part === '.' || part === '..')) {
    throw new Error('接口路径格式无效，请检查分隔符和字符编码。')
  }

  let query: Pair[] | undefined
  const notes: string[] = []
  if (marker >= 0) {
    query = []
    let removed = false
    for (const [name, value] of new URLSearchParams(resource.slice(marker + 1))) {
      const normalized = name.toLowerCase().replace(/[^a-z0-9]/g, '')
      const secret = /^(?:authorization|auth|credentials?|cookie|setcookie|session|sig)$/.test(normalized) ||
        /(?:password|passwd|token|secret|apikey|accesskey|privatekey|signature|sessionid)$/.test(normalized)
      if (secret && !/^\{\{[A-Za-z_][A-Za-z0-9_]{0,31}\}\}$/.test(value)) {
        removed = true
        continue
      }
      if (!/^[A-Za-z_][A-Za-z0-9_.-]{0,63}$/.test(name) || value.length > 256 || query.length >= 24) {
        throw new Error('URL 的查询参数需使用有效名称，每个值最多 256 字符，每次最多 24 项。')
      }
      query.push({ name, value })
    }
    if (removed) notes.push('已移除 URL 中的凭证值，可在「鉴权」或参数表中用环境变量设置。')
  }
  if (fragment >= 0) notes.push('已忽略 URL 片段。')
  return { origin, path, query, notice: notes.join(' ') }
}

export const methods: Method[] = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS']
export const outcomeLabels: Record<JobStatus, string> = {
  completed: '已收到响应', passed: '断言通过', failed: '用例失败', error: '执行异常',
  queued: '排队中', running: '运行中', cancelled: '已取消', timed_out: '已超时',
}

export function apiRead<T>(path: string) {
  return request<T>('/api-tests' + path)
}

export function apiWrite<T>(path: string, method: 'POST' | 'PUT' | 'DELETE', input?: unknown, timeout = 15_000) {
  const csrf = account.value?.csrf_token
  if (!csrf) throw new ApiError(401, '登录已失效，请重新登录。')
  return request<T>('/api-tests' + path, {
    method, headers: { 'X-CSRF-Token': csrf }, signal: AbortSignal.timeout(timeout),
    body: input === undefined ? undefined : JSON.stringify(input),
  })
}

export function fieldPath(value: string) {
  const path = value.trim().replace(/^[$](?=\.|\[)/, '').replace(/\[(\d+)\]/g, '.$1').replace(/^\./, '')
  if (!/^(?:[A-Za-z_][A-Za-z0-9_-]*|\d+)(?:\.(?:[A-Za-z_][A-Za-z0-9_-]*|\d+))*$/.test(path)) {
    throw new Error('字段路径需使用点号或数组下标，例如 $.data.items[0].id。')
  }
  return path
}

export function parseScalarInput(text: string): JsonScalar {
  if (!text.trim()) return ''
  let decoded: unknown
  try { decoded = JSON.parse(text) } catch { return text }
  if (decoded === null || typeof decoded === 'boolean' || typeof decoded === 'string' ||
    (typeof decoded === 'number' && Number.isFinite(decoded))) return decoded
  throw new Error('变量和数据单元格支持文本、数字、布尔值和 null。')
}

export function timeLabel(value: string | null) {
  if (!value) return '—'
  const time = new Date(value)
  return Number.isNaN(time.getTime()) ? value : time.toLocaleString('zh-CN', { hour12: false })
}

export function downloadFile(name: string, text: string, media: string) {
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([text], { type: media }))
  link.download = name
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000)
}
