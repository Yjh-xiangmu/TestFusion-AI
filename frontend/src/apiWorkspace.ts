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
export type Pair = { name: string; value: string; enabled?: boolean }
export type Auth =
  | { kind: 'none' }
  | { kind: 'bearer'; token: string }
  | { kind: 'basic'; username: string; password: string }
  | { kind: 'api_key'; name: string; value: string }
export type Extraction = { name: string; source: 'json' | 'regex' | 'header'; field: string; secret: boolean; visible?: boolean; group?: number }
export type ScopeType = 'global' | 'project' | 'module' | 'api'
export type Scope = { scope_type: ScopeType; scope_id: number | null }
export type VariableChoice = {
  name: string; scope: ScopeType | 'extract' | 'temp' | 'csv' | 'environment'
  label: string; example: string; overrides?: string | null
}
export type VariableRule = {
  kind: 'mobile_cn' | 'mobile_tw' | 'name_zh' | 'email' | 'integer' | 'uuid' | 'timestamp'
  minimum?: number; maximum?: number
}
export type PoolVariable = Scope & {
  id: number | null; name: string; category: string; source_type: 'fixed' | 'random' | 'ai' | 'python'
  value: JsonScalar; rule: VariableRule | null; script: string; secret: boolean; description: string; overrides?: string | null
}
export type Pool = { categories: string[]; items: PoolVariable[]; effective: PoolVariable[] }
export type PoolHeader = {
  id: number
  scope_type: Exclude<ScopeType, 'api'>
  scope_id: number | null
  name: string
  value: string
  enabled: boolean
  description: string
  overrides?: string | null
}
export type HeaderPool = { items: PoolHeader[]; effective: PoolHeader[] }
export type TreeLocation = { project_id: number | null; module_id: number | null; flow_id?: number | null }
export type TreeNode = { kind: 'case' | 'flow'; id: number; source_flow_id?: number; source_step_index?: number }
export type TreeAnchor = { kind: 'case' | 'flow'; id: number; side: 'before' | 'after'; step_index?: number }
export type TreeChange = TreeNode & { destination: TreeLocation; anchor?: TreeAnchor }
export type TreeResult = { requires_confirmation: boolean; missing_variables: string[]; dataset_needs_selection: boolean; node?: ApiCase | Scenario }
export type DatasetReadMode = 'sequential' | 'stop' | 'cycle' | 'random'
export type LiveExtraction = {
  name: string; value: JsonScalar; case_id: number | null; scenario_id: number | null
  collection_id: number | null; folder_id: number | null; origin: string | null; target_id?: string | null
  step: number; source: string; field: string; secret: boolean
}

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
  variables_used?: { name: string; source: string; secret: boolean; value?: JsonScalar }[]
  skipped?: boolean
  wait_ms?: number
}

export interface WorkspaceRequest {
  target_id: string
  origin?: string | null
  method: Method
  path: string
  query: Pair[]
  headers: Pair[]
  disabled_inherited_headers?: string[]
  cookies?: Pair[]
  auth?: Auth
  body_mode?: BodyMode
  json_body: JsonValue
  form_body?: Pair[]
  files?: { name: string; filename: string; content_base64: string }[]
  raw_body?: string
  raw_content_type?: 'text/plain' | 'application/xml' | 'application/octet-stream' | 'application/json'
  pre_script?: string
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
  flow_id?: number | null
  sort_order?: number
  last_run_at: string | null
  last_status: Outcome | null
}

export interface ScenarioStep {
  case_id: number
  extract?: Record<string, string>
  extract_headers?: Record<string, string>
  extraction_rules?: Extraction[]
  enabled?: boolean
  wait_ms?: number
}

export type Scenario = {
  id: number; name: string; steps: ScenarioStep[]; failure_policy: 'stop' | 'continue'
  collection_id?: number | null; folder_id?: number | null; sort_order?: number
  repeat?: number; dataset_id?: number | null; read_mode?: DatasetReadMode | null
}
export type RunStep = {
  case_id: number | null; name: string; result: RunResult
  step_number?: number | null; wait_ms?: number; skipped?: boolean
}
export type RunRecord = {
  id: number; case_id: number | null; scenario_id: number | null; name: string
  created_at: string; status: Outcome; steps: RunStep[]; environment_name?: string | null
  live_extractions?: LiveExtraction[]
}
export type Workspace = { cases: ApiCase[]; scenarios: Scenario[]; runs: RunRecord[] }
export type Target = { id: string; name: string; origin: string; routes: { method: Method; path: string }[] }
export type Collection = { id: number; name: string; variable_count?: number }
export type ProjectDatabaseTarget = { host: string; port: number; database_name: string; username: string }
export type ProjectDatabaseInput = ProjectDatabaseTarget & { name: string; description: string; password?: string }
export type ProjectDatabase = Omit<ProjectDatabaseInput, 'password'> & {
  id: number; collection_id: number; db_type: 'mysql'; has_password: boolean; created_at: string; updated_at: string
}
export type ProjectDatabaseTable = {
  name: string; columns: { name: string; type: string; nullable: boolean; key: string }[]
}
export type SqlKnowledgeColumn = ProjectDatabaseTable['columns'][number] & { comment?: string }
export type SqlKnowledgeTable = { name: string; comment: string; columns: SqlKnowledgeColumn[] }
export type SqlFieldNote = { name: string; description: string; unit: string; values: string }
export type SqlTableNote = { name: string; description: string; aliases: string[]; fields: SqlFieldNote[] }
export type SqlJoinColumns = { from_column: string; to_column: string }
export type SqlRelationCardinality = 'unknown' | 'one_to_one' | 'one_to_many' | 'many_to_one' | 'many_to_many'
export type SqlKnowledgeRelation = {
  from_table: string; to_table: string; columns: SqlJoinColumns[]; cardinality: SqlRelationCardinality; description: string
}
export type SqlForeignKey = Pick<SqlKnowledgeRelation, 'from_table' | 'to_table' | 'columns'> & { name: string; source: 'foreign_key' }
export type SqlKnowledgeCatalog = { mysql_version: string; tables: SqlKnowledgeTable[]; foreign_keys: SqlForeignKey[] }
export type SqlKnowledgeDocument = {
  scope_key: string; revision: number; table_notes: SqlTableNote[]; relations: SqlKnowledgeRelation[]
}
export type ProjectSqlResult = {
  columns: string[]; rows: JsonScalar[][]; row_count: number; truncated: boolean; affected_rows: number | null; duration_ms: number
}
export type ProjectSqlMode = 'script' | 'selection' | 'ai'
export type ProjectSqlRunStatus = 'finished' | 'error' | 'incomplete'
export type ProjectSqlRun = {
  sql: string; mode: ProjectSqlMode; status: ProjectSqlRunStatus; duration_ms: number; history_id: number | null
  connection_name: string; database_name: string; created_at?: string
  results: Omit<ProjectSqlResult, 'affected_rows'>[]
  messages: { index: number; level: 'success' | 'error' | 'notice'; text: string; duration_ms: number; warning_count: number }[]
}
export type ProjectSqlHistory = {
  id: number; status: ProjectSqlRunStatus; mode: ProjectSqlMode; result_count: number; duration_ms: number; created_at: string
}
export type ProjectTablePage = { columns: string[]; rows: JsonScalar[][]; has_more: boolean; truncated: boolean }
export type ProjectSqlDraft = {
  sql: string; summary: string
  context: {
    tables: string[]; total_tables?: number; limited: boolean
    relations: (SqlKnowledgeRelation & { source: 'foreign_key' | 'manual'; name: string })[]
  }
}
export type Folder = { id: number; name: string; collection_id: number; variable_count?: number }
export type SavedVariable = { name: string; secret: boolean; value: JsonScalar; configured: boolean }
export type Environment = { id: number; name: string; target_id: string; authorized: boolean; variables: SavedVariable[] }
export type Dataset = {
  id: number; name: string; row_count: number; columns: string[]; scope_type?: Exclude<ScopeType, 'api'>
  scope_id?: number | null; category?: string; delimiter?: string; has_header?: boolean; read_mode?: DatasetReadMode
}
export type DataRow = Record<string, JsonScalar>
export type Library = {
  targets: Target[]; environments: Environment[]; variables: SavedVariable[]
  collections: Collection[]; folders: Folder[]; datasets: Dataset[]
  public_read_enabled: boolean
  local_send_enabled: boolean
}
export type JobStatus = Outcome | 'queued' | 'running' | 'cancelled' | 'timed_out'
export type Job = {
  id: number; name: string; status: JobStatus; cancel_requested: boolean
  environment_name: string | null; dataset_name: string | null; total: number; finished_steps: number
  counts: Partial<Record<Outcome, number>>; created_at: string; started_at: string | null
  finished_at: string | null; message: string | null
}
export type JobStep = RunStep & { row_number: number; step_number: number; created_at: string; live_extractions?: LiveExtraction[] }
export type JobReport = { job: Job; steps: JobStep[] }
export type BugDraft = {
  id: number; title: string; source: string; created_at: string; result: RunResult
  severity?: 'fatal' | 'major' | 'normal' | null; assignee?: string
}
export type BugSource = {
  kind: 'run' | 'job'; source_id: number; step_number: number; row_number?: number
  name: string; result: RunResult
}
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
    for (const [name, value] of new URLSearchParams(resource.slice(marker + 1))) {
      if (!/^[A-Za-z_][A-Za-z0-9_.-]{0,63}$/.test(name) || value.length > 256 || query.length >= 24) {
        throw new Error('URL 的查询参数需使用有效名称，每个值最多 256 字符，每次最多 24 项。')
      }
      query.push({ name, value })
    }
  }
  if (fragment >= 0) notes.push('已忽略 URL 片段。')
  return { origin, path, query, notice: notes.join(' ') }
}

export const methods: Method[] = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS']
export const outcomeLabels: Record<JobStatus, string> = {
  completed: '已收到响应', passed: '断言通过', failed: '用例失败', error: '执行异常',
  queued: '排队中', running: '运行中', cancelled: '已取消', timed_out: '已超时',
}

export const requestTimeoutMs = { minimum: 250, default: 30_000, maximum: 120_000 } as const
export const defaultJobTimeoutSeconds = 300
export const projectDatabaseWaitMs = { connection: 90_000, execution: 155_000, ai: 320_000 } as const

export function httpExecutionBrowserWait(timeoutMs: number = requestTimeoutMs.default) {
  return timeoutMs + 15_000
}

export function apiRead<T>(path: string, timeoutMs?: number) {
  return request<T>('/api-tests' + path, { signal: timeoutMs === undefined ? undefined : AbortSignal.timeout(timeoutMs) })
}

export function projectDatabasePath(projectId: number, databaseId?: number) {
  const base = '/projects/' + projectId + '/databases'
  return databaseId === undefined ? base : base + '/' + databaseId
}

export function sqlRelationshipLabel(relation: Pick<SqlKnowledgeRelation, 'from_table' | 'to_table' | 'columns'>) {
  return relation.columns.map(pair =>
    relation.from_table + '.' + pair.from_column + ' = ' + relation.to_table + '.' + pair.to_column,
  ).join(' AND ')
}

export function apiWrite<T>(path: string, method: 'POST' | 'PUT' | 'DELETE', input?: unknown, timeout = 15_000) {
  const csrf = account.value?.csrf_token
  if (!csrf) throw new ApiError(401, '登录已失效，请重新登录。')
  return request<T>('/api-tests' + path, {
    method, headers: { 'X-CSRF-Token': csrf }, signal: AbortSignal.timeout(timeout),
    body: input === undefined ? undefined : JSON.stringify(input),
  })
}

export const scopeLabels: Record<ScopeType, string> = { global: '全局', project: '项目', module: '模块', api: '接口私有' }
export const datasetModes: Record<DatasetReadMode, string> = { sequential: '顺序读取全部行', stop: '按轮数读取，读完停止', cycle: '循环复用', random: '随机抽取' }

export function datasetsFor(datasets: Dataset[], project: number | null, module: number | null) {
  return datasets.filter(item => !item.scope_type || item.scope_type === 'global' ||
    (item.scope_type === 'project' && item.scope_id === project) ||
    (item.scope_type === 'module' && item.scope_id === module))
}

export function readPool(scope: Scope, inherited = true) {
  const query = new URLSearchParams({ scope_type: scope.scope_type, inherited: String(inherited) })
  if (scope.scope_id !== null) query.set('scope_id', String(scope.scope_id))
  return apiRead<Pool>('/pools?' + query)
}

export function readHeaderPool(scope: Scope, inherited = true) {
  const query = new URLSearchParams({ scope_type: scope.scope_type, inherited: String(inherited) })
  if (scope.scope_id !== null) query.set('scope_id', String(scope.scope_id))
  return apiRead<HeaderPool>('/pools/headers?' + query)
}

export async function changeTreeNode(action: 'move' | 'copy', change: TreeChange, confirm: (message: string) => Promise<boolean>) {
  const path = '/tree/' + action
  const reply = await apiWrite<TreeResult>(path, 'POST', change)
  if (!reply.requires_confirmation) return reply
  const lines = [
    reply.missing_variables.length ? '目标位置缺少变量 ' + reply.missing_variables.join('、') + '。' : '',
    reply.dataset_needs_selection ? '当前 CSV 数据集不适用于目标位置，移动后请重新选择。' : '',
  ].filter(Boolean)
  return await confirm(lines.join('\n') + '\n继续操作？')
    ? apiWrite<TreeResult>(path, 'POST', { ...change, confirm_missing: true }) : undefined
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

export function formatResponseBody(body: string, truncated = false) {
  if (truncated || !body) return { text: body, json: false }
  try { return { text: JSON.stringify(JSON.parse(body), null, 2), json: true } }
  catch { return { text: body, json: false } }
}

export function highlightResponseBody(body: string, json: boolean) {
  if (!json) return [{ text: body, kind: '' }]
  const parts = []
  let offset = 0
  for (const match of body.matchAll(/"(?:\\.|[^"\\])*"(?:\s*:)?|\b(?:true|false|null)\b|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g)) {
    const index = match.index
    if (index > offset) parts.push({ text: body.slice(offset, index), kind: '' })
    const token = match[0]
    const kind = token.startsWith('"') ? (token.endsWith(':') ? 'jk' : 'js')
      : token === 'null' ? 'jl' : token === 'true' || token === 'false' ? 'jb' : 'jn'
    parts.push({ text: token, kind })
    offset = index + token.length
  }
  if (offset < body.length) parts.push({ text: body.slice(offset), kind: '' })
  return parts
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
