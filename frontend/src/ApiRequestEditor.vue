<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, useId, watch } from 'vue'
import { ApiError, describeError } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'
import ApiSplitPane from './ApiSplitPane.vue'
import ApiVariableMenu from './ApiVariableMenu.vue'
import {
  apiWrite, detectImportFormat, fieldPath, methods, parseRequestAddress, parseScalarInput, requestTimeoutMs, scopeLabels,
  type Assertion, type Auth, type BodyMode, type Collection, type DataRow, type Extraction,
  type Folder, type ImportDraft, type JsonValue, type Method, type Operator, type Pair,
  type PoolHeader, type PoolVariable, type Target, type VariableChoice, type WorkspaceRequest,
} from './apiWorkspace'

type SendMode = 'target' | 'local' | 'public'
type EditablePair = { enabled: boolean; name: string; value: string }
type RuleEditor = { enabled: boolean; kind: Assertion['kind']; field: string; expected: string; operator: Operator }
type EditableExtraction = Extraction & { enabled: boolean }
type Upload = NonNullable<WorkspaceRequest['files']>[number]
type PastePart = 'request' | 'headers' | 'body'

const props = defineProps<{
  title: string
  collectionId: number | null
  folderId: number | null
  collections: Collection[]
  folders: Folder[]
  caseId?: number
  flowId?: number | null
  flowLabel?: string
  stacked?: boolean
  targets: Target[]
  environmentTarget?: Target
  variableNames: string[]
  resolvedVars: Record<string, string>
  chainVariables?: string[]
  scopedVariables?: PoolVariable[]
  inheritedHeaders?: PoolHeader[]
  csvColumns?: string[]
  busy: boolean
  sending?: boolean
  initialRequest: WorkspaceRequest
  initialNotice?: string
  showBody?: boolean
  publicReadEnabled: boolean
  localSendEnabled: boolean
}>()

const emit = defineEmits<{
  'update:title': [value: string]
  'update:collectionId': [value: number | null]
  'update:folderId': [value: number | null]
  submit: [mode: SendMode]
  save: []
  openAi: []
  changeLayout: []
  returnToFlow: []
  openLoop: []
  openPool: [tab?: 'fixed' | 'headers']
  variablesChanged: []
  addToChain: []
  duplicate: []
  exportPytest: []
  remove: []
  importRequest: [draft: ImportDraft]
  change: [method: Method]
}>()

const editorId = useId()
const variableListId = 'api-vars-' + editorId
const pasteLabels = { request: '粘贴接口请求（URL / cURL / 浏览器请求）', headers: '粘贴请求头', body: '粘贴 JSON 请求体' } as const

const section = ref<'params' | 'headers' | 'auth' | 'body' | 'pre' | 'extract' | 'assertions' | 'temp'>('body')
const targetId = ref('unconfigured')
const method = ref<Method>('GET')
const address = ref('')
let committedAddress = ''
let editorVersion = 0
const timeoutMs = ref<number>(requestTimeoutMs.default)
const query = ref<EditablePair[]>([])
const headers = ref<EditablePair[]>([])
const disabledInheritedHeaders = ref<string[]>([])
const cookies = ref<EditablePair[]>([])
const form = ref<EditablePair[]>([])
const uploads = shallowRef<Upload[]>([])
const uploadField = ref('file')
const editorError = ref('')
const editorNotice = ref('')
const pasteOpen = ref(false)
const pastePart = ref<PastePart>('request')
const pasteSource = ref('')
const pasteField = ref<HTMLTextAreaElement>()
const pasteDrafts = shallowRef<ImportDraft[]>([])
const importing = ref(false)
const authKind = ref<Auth['kind']>('none')
const authName = ref('X-Api-Key')
const authValue = ref('')
const username = ref('')
const password = ref('')
const bodyMode = ref<BodyMode>('none')
const body = ref('')
const contentType = ref<NonNullable<WorkspaceRequest['raw_content_type']>>('text/plain')
const rules = ref<RuleEditor[]>([{ enabled: true, kind: 'status', field: '', expected: '200', operator: 'eq' }])
const extract = ref<EditableExtraction[]>([])
const temporary = ref<EditablePair[]>([])
const preScript = ref('')
const addressField = ref<HTMLInputElement>()
const bodyField = ref<HTMLTextAreaElement>()
const privateName = ref('')
const privateValue = ref('')
const privateSecret = ref(false)
const savingPrivate = ref(false)
const requestOptions = ref(false)
const jsonFieldOpen = ref(false)
const jsonFieldName = ref('')
const jsonFieldValue = ref('')
const privateItems = computed(() => props.scopedVariables?.filter(item =>
  item.scope_type === 'api' && item.scope_id === props.caseId,
) ?? [])
const scriptTemplates = [
  { name: '随机手机号段', code: 'vars["phone"] = "0911" + str(random.randint(100000, 999999))' },
  { name: '毫秒时间戳', code: 'vars["timestamp"] = int(time.time() * 1000)' },
  { name: 'MD5 签名', code: 'vars["signature"] = hashlib.md5(str(int(time.time()))).hexdigest()' },
  { name: '订单流水号', code: 'vars["order_no"] = "TF-" + str(random.randint(100000, 999999))' },
]

function insertVariable(name: string, target: 'address' | 'body') {
  const input = target === 'address' ? addressField.value : bodyField.value
  const state = target === 'address' ? address : body
  const start = input?.selectionStart ?? state.value.length
  const end = input?.selectionEnd ?? start
  const token = '{{' + name + '}}'
  const prefix = target === 'address' && !state.value ? '/' : ''
  state.value = state.value.slice(0, start) + prefix + token + state.value.slice(end)
  void nextTick(() => {
    input?.focus()
    input?.setSelectionRange(start + prefix.length + token.length, start + prefix.length + token.length)
  })
}

function insertScript(code: string) {
  if (preScript.value.length + code.length + 1 <= 4096) preScript.value += (preScript.value ? '\n' : '') + code
}

function addJsonField() {
  const name = jsonFieldName.value.trim()
  if (!name) return
  editorError.value = ''
  try {
    const current = body.value.trim() ? JSON.parse(body.value) : {}
    if (current === null || typeof current !== 'object' || Array.isArray(current)) {
      throw new Error('添加字段需要 JSON 对象。')
    }
    if (Object.hasOwn(current, name)) throw new Error('字段已存在，可在请求体里直接修改它的值。')
    const input = jsonFieldValue.value
    let value: JsonValue
    try { value = JSON.parse(input) } catch { value = input }
    const updated = JSON.stringify({ ...current, [name]: value }, null, 2)
    if (updated.length > 12000) throw new Error('请求体最多 12000 个字符。')
    body.value = updated
    jsonFieldName.value = ''
    jsonFieldValue.value = ''
    jsonFieldOpen.value = false
  } catch (error) {
    editorError.value = error instanceof SyntaxError ? '请先修正请求体里的 JSON 格式。' : (error as Error).message
  }
}

async function changePrivate(item?: PoolVariable) {
  if (props.caseId === undefined || savingPrivate.value) return
  const name = privateName.value.trim()
  if (!item && !/^[A-Za-z_][A-Za-z0-9_]{0,31}$/.test(name)) {
    editorError.value = '请填写有效的变量名（字母或下划线开头）。'
    return
  }
  editorError.value = ''
  savingPrivate.value = true
  try {
    if (item?.id != null) await apiWrite('/pools/' + item.id, 'DELETE')
    else await apiWrite('/pools', 'POST', {
      scope_type: 'api', scope_id: props.caseId, name,
      value: privateSecret.value ? privateValue.value : parseScalarInput(privateValue.value), secret: privateSecret.value,
    })
    privateName.value = ''
    privateValue.value = ''
    privateSecret.value = false
    emit('variablesChanged')
  } catch (failure) { editorError.value = describeError(failure) }
  finally { savingPrivate.value = false }
}

const addressDetails = computed(() => {
  try { return parseRequestAddress(address.value) } catch { return undefined }
})
const matchingTargets = computed(() => props.targets.filter(target => target.origin === addressDetails.value?.origin))
const activeTarget = computed(() => {
  const input = addressDetails.value
  if (!input) return undefined
  if (props.environmentTarget) return !input.origin || props.environmentTarget.origin === input.origin ? props.environmentTarget : undefined
  const selected = props.targets.find(target => target.id === targetId.value)
  if (!input.origin || selected?.origin === input.origin) return selected
  return matchingTargets.value.length === 1 ? matchingTargets.value[0] : undefined
})
const suggestedVariables = computed(() => Array.from(new Set([...props.variableNames, ...(props.chainVariables ?? [])])))
const readOnlyMethod = computed(() => ['GET', 'HEAD', 'OPTIONS'].includes(method.value))
const canLocalSend = computed(() => {
  const origin = addressDetails.value?.origin
  return props.localSendEnabled && !!origin && !props.environmentTarget
})
const canReadPublic = computed(() => {
  const origin = addressDetails.value?.origin
  return props.publicReadEnabled && !!origin && /^https?:\/\/[^:]+$/.test(origin) &&
    !props.environmentTarget && targetId.value === 'unconfigured' && !matchingTargets.value.length &&
    ['GET', 'HEAD'].includes(method.value)
})
const availableFolders = computed(() => props.folders.filter(f => f.collection_id === props.collectionId))
const locationLabel = computed(() => [
  props.collections.find(item => item.id === props.collectionId)?.name,
  availableFolders.value.find(item => item.id === props.folderId)?.name,
].filter(Boolean).join(' / ') || '未归类')

const localVarMap = computed(() => {
  const merged: Record<string, string> = { ...props.resolvedVars }
  for (const row of temporary.value) {
    if (row.enabled && row.name.trim()) merged[row.name.trim()] = row.value
  }
  return merged
})

const variableChoices = computed<VariableChoice[]>(() => suggestedVariables.value.map(name => {
  const item = props.scopedVariables?.find(variable => variable.name === name)
  let scope: VariableChoice['scope'] = item?.scope_type ?? 'environment'
  let label = item ? scopeLabels[item.scope_type] : '环境'
  if (props.csvColumns?.includes(name) && !item) { scope = 'csv'; label = 'CSV' }
  if (props.chainVariables?.includes(name)) { scope = 'extract'; label = '上游提取' }
  if (temporary.value.some(row => row.enabled && row.name.trim() === name)) { scope = 'temp'; label = '临时' }
  return { name, scope, label, example: localVarMap.value[name] ?? (scope === 'csv' ? '循环时读取' : ''), overrides: item?.overrides }
}))

const ownActiveHeaderNames = computed(() => new Set(
  headers.value.filter(row => row.enabled && row.name.trim()).map(row => row.name.trim().toLowerCase()),
))
const disabledHeaderSet = computed(() => new Set(disabledInheritedHeaders.value.map(item => item.toLowerCase())))
const inheritedList = computed(() => props.inheritedHeaders ?? [])
const activeInheritedCount = computed(() => inheritedList.value.filter(item =>
  !disabledHeaderSet.value.has(item.name.toLowerCase()) && !ownActiveHeaderNames.value.has(item.name.toLowerCase()),
).length)

function isInheritedEnabled(name: string) {
  return !disabledHeaderSet.value.has(name.toLowerCase())
}

function toggleInheritedHeader(name: string, enabled: boolean) {
  const lower = name.toLowerCase()
  const next = disabledInheritedHeaders.value.filter(item => item.toLowerCase() !== lower)
  if (!enabled) next.push(name)
  disabledInheritedHeaders.value = next
}

function interpolatePreview(text: string) {
  return text.replace(/\{\{\s*([A-Za-z_][A-Za-z0-9_]{0,31})\s*\}\}/g, (raw, key: string) =>
    Object.prototype.hasOwnProperty.call(localVarMap.value, key) ? localVarMap.value[key] : raw,
  )
}

const previewUrl = computed(() => {
  const raw = address.value.trim()
  if (!raw) return '等待填写接口地址…'
  const base = raw.startsWith('/') && activeTarget.value ? activeTarget.value.origin + raw : raw
  let url = interpolatePreview(base)
  const activeParams = query.value.filter(p => p.enabled && p.name.trim())
  if (activeParams.length) {
    const qs = activeParams.map(p => `${encodeURIComponent(p.name.trim())}=${encodeURIComponent(interpolatePreview(p.value))}`).join('&')
    url += (url.includes('?') ? '&' : '?') + qs
  }
  return url
})

const tabCounts = computed(() => ({
  params: query.value.filter(r => r.enabled && r.name.trim()).length,
  headers: headers.value.filter(r => r.enabled && r.name.trim()).length + activeInheritedCount.value,
  auth: (authKind.value !== 'none' ? 1 : 0) + cookies.value.filter(c => c.enabled && c.name.trim()).length,
  body: !readOnlyMethod.value && bodyMode.value !== 'none' ? 1 : 0,
  extract: extract.value.filter(r => r.enabled && r.name.trim()).length,
  assertions: rules.value.filter(r => r.enabled).length,
  temp: temporary.value.filter(r => r.enabled && r.name.trim()).length,
}))

function applyAddress(value: string, replaceQuery = false) {
  const input = parseRequestAddress(value)
  const next = (input.origin ?? '') + input.path
  if (input.query !== undefined || replaceQuery) {
    query.value = (input.query ?? []).map(item => ({ enabled: true, name: item.name, value: item.value }))
  }
  if (input.origin) {
    const candidates = props.targets.filter(target => target.origin === input.origin)
    if (!candidates.some(target => target.id === targetId.value)) {
      targetId.value = candidates.length === 1 ? candidates[0].id : 'unconfigured'
    }
  }
  address.value = committedAddress = next
  return input
}

function finishAddress() {
  if (address.value === committedAddress || !address.value.trim()) return
  editorError.value = ''
  editorNotice.value = ''
  try {
    const input = applyAddress(address.value)
    editorNotice.value = input.notice
  } catch (failure) {
    editorError.value = failure instanceof Error ? failure.message : '无法识别接口地址。'
  }
}

function submitRequest() {
  editorError.value = ''
  try {
    const input = applyAddress(address.value)
    if (input.notice) editorNotice.value = input.notice
    if (props.environmentTarget) {
      if (input.origin && input.origin !== props.environmentTarget.origin) {
        throw new Error('当前环境的地址与请求 URL 不同，请切回「直接按 URL 发送」或修改地址。')
      }
      emit('submit', 'target')
      return
    }
    if (!input.origin && activeTarget.value) { emit('submit', 'target'); return }
    if (canLocalSend.value) { emit('submit', 'local'); return }
    if (activeTarget.value) { emit('submit', 'target'); return }
    if (canReadPublic.value) { emit('submit', 'public'); return }
    if (!input.origin) throw new Error('请填写完整 URL（例如 http://127.0.0.1:8080/api/test），或先选择测试环境。')
    throw new Error('当前后端未开启直接发送模式，请检查服务端配置或选择已授权目标。')
  } catch (failure) {
    editorError.value = failure instanceof Error ? failure.message : '无法发送请求。'
  }
}

function useTarget(id: string) {
  try {
    if (!address.value.trim()) {
      targetId.value = id
      const target = props.targets.find(item => item.id === id)
      if (target) address.value = committedAddress = target.origin + '/'
      return
    }
    const input = applyAddress(address.value)
    targetId.value = id
    const target = props.targets.find(item => item.id === id)
    if (target && input.origin && input.origin !== target.origin) address.value = committedAddress = target.origin + input.path
    editorError.value = ''
    editorNotice.value = input.notice
  } catch (failure) {
    editorError.value = failure instanceof Error ? failure.message : '无法切换接口目标。'
  }
}

function closePaste() {
  pasteOpen.value = false
  pasteSource.value = ''
  pasteDrafts.value = []
}

function fillDraft(draft: ImportDraft, part: PastePart = 'request') {
  const req = draft.request
  let notice: string
  if (part === 'headers') {
    const imported = new Set(req.headers.map(item => item.name.toLowerCase()))
    const merged: EditablePair[] = [
      ...headers.value.filter(item => !imported.has(item.name.trim().toLowerCase())),
      ...req.headers.map(item => ({ enabled: true, name: item.name, value: item.value })),
    ]
    if (merged.length > 24) throw new Error('最多可保留 24 行请求头，请先整理已有请求头。')
    headers.value = merged
    if (req.auth && req.auth.kind !== 'none') loadAuth(req.auth)
    section.value = 'headers'
    notice = req.headers.length ? '已填入请求头。' : '已在「鉴权」中填入认证方式。'
  } else if (part === 'body') {
    if (readOnlyMethod.value) throw new Error('请先切换为 POST、PUT、PATCH 或 DELETE。')
    loadBody(req)
    section.value = 'body'
    notice = '已填入请求体。'
  } else {
    closePaste()
    emit('importRequest', draft)
    return
  }
  editorNotice.value = [notice, ...draft.warnings].join(' ')
  closePaste()
}

async function inspectPaste(source: string, part: PastePart) {
  const text = source.trim()
  if (!text || importing.value || props.busy) return
  editorError.value = ''
  editorNotice.value = ''
  const version = editorVersion
  try {
    if (part === 'request' && !/[\r\n]/.test(text) && (/^https?:\/\//i.test(text) || text.startsWith('/'))) {
      const input = applyAddress(text, true)
      section.value = 'params'
      editorNotice.value = ['已填入接口地址和查询参数。', input.notice].filter(Boolean).join(' ')
      closePaste()
      return
    }
    if (new TextEncoder().encode(text).length > 256 * 1024) throw new Error('粘贴内容最多 256 KiB。')
    importing.value = true
    const format = part === 'request' ? detectImportFormat(text) : part
    const result = await apiWrite<{ drafts: ImportDraft[] }>('/import', 'POST', { format, text })
    if (version !== editorVersion) return
    if (result.drafts.length === 1) fillDraft(result.drafts[0], part)
    else {
      pasteOpen.value = true
      pastePart.value = part
      pasteSource.value = ''
      pasteDrafts.value = result.drafts
    }
  } catch (failure) {
    if (version !== editorVersion) return
    editorError.value = failure instanceof ApiError ? describeError(failure) : failure instanceof Error ? failure.message : '无法识别这段内容。'
    pasteOpen.value = true
    pastePart.value = part
    pasteDrafts.value = []
    pasteSource.value = text.length <= 262144 ? text : ''
  } finally {
    importing.value = false
  }
}

function handlePaste(event: ClipboardEvent, part: PastePart) {
  const text = event.clipboardData?.getData('text/plain')
  if (!text?.trim()) return
  event.preventDefault()
  void inspectPaste(text, part)
}

async function pasteFromClipboard(part: PastePart) {
  if (pasteOpen.value && pastePart.value === part) {
    await nextTick()
    pasteField.value?.focus()
    return
  }
  closePaste()
  pastePart.value = part
  const version = editorVersion
  try {
    const text = await navigator.clipboard?.readText()
    if (version !== editorVersion) return
    if (text?.trim()) { await inspectPaste(text, part); return }
  } catch {
    // 浏览器未授权直接读取剪贴板时展开手动粘贴框
  }
  if (version !== editorVersion) return
  pasteOpen.value = true
  await nextTick()
  pasteField.value?.focus()
}

function replaceMethod(event: Event) {
  const next = (event.target as HTMLSelectElement).value as Method
  if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(next) && bodyMode.value === 'none') {
    bodyMode.value = 'json'
    section.value = 'body'
  }
  method.value = next
}

function parseJson(value: string): JsonValue {
  try { return JSON.parse(value) as JsonValue }
  catch { throw new Error('请求体或断言中的 JSON 格式无效，请检查英文双引号与逗号。') }
}

function formatJson() {
  editorError.value = ''
  try {
    if (!body.value.trim()) { body.value = '{\n  \n}'; return }
    body.value = JSON.stringify(parseJson(body.value), null, 2)
  } catch (failure) {
    editorError.value = failure instanceof Error ? failure.message : 'JSON 无法格式化。'
  }
}

function authInput(value: string, label: string) {
  const trimmed = value.trim()
  if (!trimmed) throw new Error(`请填写${label}，可直接输入值或使用 {{变量名}}。`)
  return trimmed
}

function selectAuth(): Auth {
  if (authKind.value === 'bearer') return { kind: 'bearer', token: authInput(authValue.value, 'Bearer Token') }
  if (authKind.value === 'basic') {
    return {
      kind: 'basic',
      username: authInput(username.value, '基础鉴权用户名'),
      password: authInput(password.value, '基础鉴权密码'),
    }
  }
  if (authKind.value === 'api_key') {
    const name = authName.value.trim()
    if (!name) throw new Error('请填写 API Key 请求头名称。')
    return { kind: 'api_key', name, value: authInput(authValue.value, 'API Key 值') }
  }
  return { kind: 'none' }
}

function activePairs(rows: EditablePair[]): Pair[] {
  const enabled = rows.filter(item => item.enabled).map(item => ({ name: item.name.trim(), value: item.value }))
  if (enabled.some(item => !item.name && item.value !== '')) throw new Error('请填写已启用参数或请求头的字段名。')
  return enabled.filter(item => item.name)
}

function readVariables(): DataRow {
  const entries = activePairs(temporary.value)
  const names = entries.map(item => item.name)
  if (new Set(names).size !== names.length || names.some(name => !/^[A-Za-z_][A-Za-z0-9_]{0,31}$/.test(name))) {
    throw new Error('临时变量名称需以字母或下划线开头且不能重复。')
  }
  return Object.fromEntries(entries.map(item => [item.name, parseScalarInput(item.value)]))
}

function prepareAssertions(): Assertion[] {
  return rules.value.filter(rule => rule.enabled).map(rule => {
    if (rule.kind === 'text') return { kind: 'text', expected: rule.expected }
    if (rule.kind === 'json_field') {
      return { kind: 'json_field', field: fieldPath(rule.field), expected: parseJson(rule.expected), operator: rule.operator }
    }
    const expected = Number(rule.expected)
    if (!Number.isInteger(expected) || !rule.expected.trim()) throw new Error('状态码和耗时断言需填写整数。')
    if (rule.kind === 'duration') return { kind: 'duration', expected }
    return { kind: 'status', expected, operator: rule.operator === 'ne' ? 'ne' : 'eq' }
  })
}

function readRequest(): WorkspaceRequest {
  if (importing.value) throw new Error('正在识别粘贴的请求，请稍候。')
  const timeout = Number(timeoutMs.value)
  if (!Number.isSafeInteger(timeout) || timeout < requestTimeoutMs.minimum || timeout > requestTimeoutMs.maximum) {
    throw new Error('请求超时时间须为 ' + requestTimeoutMs.minimum + ' 至 ' + requestTimeoutMs.maximum + ' 毫秒。')
  }
  const input = applyAddress(address.value)
  if (input.notice) editorNotice.value = input.notice
  const mode = readOnlyMethod.value ? 'none' : bodyMode.value
  return {
    target_id: targetId.value, origin: input.origin, method: method.value, path: input.path, timeout_ms: timeout,
    query: query.value.filter(item => item.name.trim()).map(item => ({ ...item, name: item.name.trim() })),
    headers: headers.value.filter(item => item.name.trim()).map(item => ({ ...item, name: item.name.trim() })),
    disabled_inherited_headers: [...disabledInheritedHeaders.value],
    auth: selectAuth(),
    cookies: activePairs(cookies.value).map(item => ({ name: item.name, value: authInput(item.value, 'Cookie 值') })),
    body_mode: mode, json_body: mode === 'json' && body.value.trim() ? parseJson(body.value) : null,
    form_body: mode === 'form' || mode === 'multipart' ? activePairs(form.value) : [],
    files: mode === 'multipart' ? uploads.value : [],
    raw_body: mode === 'raw' ? body.value : '', raw_content_type: contentType.value, pre_script: preScript.value,
    assertions: prepareAssertions(),
    extract: extract.value.filter(item => item.enabled && item.name.trim()).map(item => ({
      name: item.name.trim(),
      source: item.source,
      field: item.source === 'json' ? fieldPath(item.field) : item.field.trim(),
      secret: item.secret,
      visible: item.visible ?? true,
      group: item.source === 'regex' ? Number(item.group ?? 0) : 0,
    })),
  }
}

function loadAuth(auth?: Auth) {
  authKind.value = auth?.kind ?? 'none'
  authValue.value = auth?.kind === 'bearer' ? auth.token : auth?.kind === 'api_key' ? auth.value : ''
  authName.value = auth?.kind === 'api_key' ? auth.name : 'X-Api-Key'
  username.value = auth?.kind === 'basic' ? auth.username : ''
  password.value = auth?.kind === 'basic' ? auth.password : ''
}

function loadBody(request: WorkspaceRequest) {
  form.value = request.form_body?.map(item => ({ enabled: true, ...item })) ?? []
  uploads.value = request.files?.map(item => ({ ...item })) ?? []
  bodyMode.value = request.body_mode ?? (request.json_body === null ? 'none' : 'json')
  body.value = bodyMode.value === 'raw' ? request.raw_body ?? '' : request.json_body === null ? '' : JSON.stringify(request.json_body, null, 2)
  contentType.value = request.raw_content_type ?? 'text/plain'
}

function loadRequest(request: WorkspaceRequest) {
  editorVersion += 1
  targetId.value = request.target_id
  method.value = request.method
  address.value = committedAddress = (request.origin ?? '') + request.path
  timeoutMs.value = request.timeout_ms ?? requestTimeoutMs.default
  query.value = request.query.map(item => ({ ...item, enabled: item.enabled ?? true }))
  headers.value = request.headers.map(item => ({ ...item, enabled: item.enabled ?? true }))
  disabledInheritedHeaders.value = [...(request.disabled_inherited_headers ?? [])]
  cookies.value = request.cookies?.map(item => ({ enabled: true, ...item })) ?? []
  loadAuth(request.auth)
  loadBody(request)
  extract.value = request.extract?.map(item => ({ enabled: true, ...item, visible: item.visible ?? true })) ?? []
  preScript.value = request.pre_script ?? ''
  rules.value = request.assertions.map(rule => ({
    enabled: true,
    kind: rule.kind,
    field: rule.kind === 'json_field' ? rule.field : '',
    expected: rule.kind === 'json_field' ? JSON.stringify(rule.expected) : String(rule.expected),
    operator: 'operator' in rule ? rule.operator ?? 'eq' : 'eq',
  }))
  editorError.value = ''
  editorNotice.value = ''
  closePaste()
  section.value = ['POST', 'PUT', 'PATCH', 'DELETE'].includes(request.method) ? 'body' : 'params'
}

async function addUpload(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  editorError.value = ''
  const name = uploadField.value.trim()
  if (!/^[A-Za-z][A-Za-z0-9_.-]{0,63}$/.test(name) || !/^[A-Za-z0-9_. -]{1,100}$/.test(file.name) || file.size > 24 * 1024) {
    editorError.value = '文件字段名需为常规字母标识，单个文件最多 24 KiB。'
    return
  }
  try {
    const bytes = new Uint8Array(await file.arrayBuffer())
    let binary = ''
    for (const byte of bytes) binary += String.fromCharCode(byte)
    if (uploads.value.length < 2) uploads.value = [...uploads.value, { name, filename: file.name, content_base64: btoa(binary) }]
  } catch {
    editorError.value = '无法读取当前文件。'
  }
}

function updateCollection(event: Event) {
  const raw = (event.target as HTMLSelectElement).value
  emit('update:collectionId', raw ? Number(raw) : null)
  emit('update:folderId', null)
}

function updateFolder(event: Event) {
  const raw = (event.target as HTMLSelectElement).value
  emit('update:folderId', raw ? Number(raw) : null)
}

function expectedPlaceholder(kind: Assertion['kind']) {
  if (kind === 'status') return '200'
  if (kind === 'json_field') return '0 或 "ok"'
  return '期望内容'
}

loadRequest(props.initialRequest)
if (props.showBody && bodyMode.value !== 'none') section.value = 'body'
editorNotice.value = props.initialNotice ?? ''

watch([targetId, method, address, timeoutMs, query, headers, disabledInheritedHeaders, cookies, form, uploads, authKind, authName, authValue,
  username, password, bodyMode, body, contentType, rules, extract, preScript], () => emit('change', method.value), { deep: true })

defineExpose({ readRequest, readVariables })
</script>

<template>
  <form class="wb-request-form" aria-label="接口请求编辑器" @submit.prevent="submitRequest">
    <div class="req-topbar">
      <div class="req-title-row">
        <div class="req-title-main">
          <input class="req-name-edit" :value="title" maxlength="80" aria-label="接口名称" placeholder="未命名接口"
            :disabled="busy" @input="emit('update:title', ($event.target as HTMLInputElement).value)">
          <div class="wb-request-location" @keydown.esc.stop="requestOptions = false">
            <button class="pill neutral" type="button" :title="locationLabel + ' · 请求设置'"
              :aria-expanded="requestOptions" @click="requestOptions = !requestOptions">{{ locationLabel }}</button>
            <div v-if="requestOptions" class="var-dropdown open wb-request-options" role="group" aria-label="请求设置">
              <label class="field">所属项目
                <select class="select sm" :value="collectionId ?? ''" :disabled="busy || !!flowId" @change="updateCollection">
                  <option value="">未归类</option>
                  <option v-for="item in collections" :key="item.id" :value="item.id">{{ item.name }}</option>
                </select>
              </label>
              <label v-if="collectionId !== null && availableFolders.length" class="field">所属模块
                <select class="select sm" :value="folderId ?? ''" :disabled="busy || !!flowId" @change="updateFolder">
                  <option value="">项目下</option>
                  <option v-for="item in availableFolders" :key="item.id" :value="item.id">{{ item.name }}</option>
                </select>
              </label>
              <label class="field">超时时间（毫秒）
                <input v-model.number="timeoutMs" class="input sm" type="number" :min="requestTimeoutMs.minimum"
                  :max="requestTimeoutMs.maximum" step="1" :disabled="busy">
              </label>
              <label v-if="targets.length" class="field">授权目标
                <select class="select sm" :value="targetId" :disabled="busy" @change="useTarget(($event.target as HTMLSelectElement).value)">
                  <option value="unconfigured">直接按 URL 发送</option>
                  <option v-for="item in targets" :key="item.id" :value="item.id">{{ item.name }}</option>
                </select>
              </label>
              <p class="api-muted mono" :title="previewUrl">{{ previewUrl }}</p>
              <div class="api-actions">
                <button type="button" class="btn secondary xs" :disabled="busy || importing"
                  @click="requestOptions = false; pasteFromClipboard('request')">粘贴请求 / cURL</button>
                <button type="button" class="btn secondary xs" :disabled="busy" @click="requestOptions = false; emit('addToChain')">加入流程</button>
              </div>
              <div v-if="!readOnlyMethod" class="api-actions">
                <button type="button" class="btn secondary xs" :disabled="busy || importing"
                  @click="requestOptions = false; section = 'body'; pasteFromClipboard('body')">粘贴请求体</button>
                <button type="button" class="btn secondary xs" :disabled="busy"
                  @click="requestOptions = false; section = 'body'; bodyMode = 'json'; jsonFieldOpen = true">+ 添加字段</button>
                <button type="button" class="btn secondary xs" :disabled="busy"
                  @click="requestOptions = false; section = 'body'; bodyMode = 'multipart'">文件上传表单</button>
              </div>
              <div v-if="caseId" class="api-actions">
                <button type="button" class="btn secondary xs" :disabled="busy" @click="requestOptions = false; emit('duplicate')">复制接口</button>
                <button type="button" class="btn secondary xs" :disabled="busy" @click="requestOptions = false; emit('exportPytest')">导出 Pytest</button>
                <button type="button" class="btn danger xs" :disabled="busy" @click="requestOptions = false; emit('remove')">删除接口</button>
              </div>
            </div>
          </div>
          <button v-if="flowLabel" class="pill flow wb-flow-link" type="button" :title="flowLabel"
            @click="emit('returnToFlow')">⚡ {{ flowLabel }} ↗</button>
        </div>
        <div class="req-title-actions">
          <button type="button" class="btn secondary xs" :aria-label="stacked ? '切左右分栏' : '切上下分栏'"
            @click="emit('changeLayout')">{{ stacked ? '◧ 切左右分栏' : '◫ 切上下分栏' }}</button>
          <button type="button" class="btn flow xs" aria-label="AI 设计用例" :disabled="busy || importing"
            @click="emit('openAi')">✨ AI 设计此接口用例</button>
        </div>
      </div>

      <div class="url-row">
        <div class="url-group">
          <select :value="method" aria-label="请求方法" :disabled="busy || importing" @change="replaceMethod">
            <option v-for="option in methods" :key="option">{{ option }}</option>
          </select>
          <input ref="addressField" v-model="address" class="mono" aria-label="接口 URL 或路径" maxlength="8192"
            placeholder="输入完整地址（如 http://127.0.0.1:8080/api/v1/...）或相对路径 /api/..."
            spellcheck="false" autocomplete="off" required :disabled="busy || importing"
            @blur="finishAddress" @paste="handlePaste($event, 'request')">
          <ApiVariableMenu :items="variableChoices" label="向 URL 插入变量" :disabled="busy" @insert="insertVariable($event, 'address')" />
        </div>
        <button type="submit" class="btn primary" aria-label="发送请求" :disabled="busy || importing || !address.trim()">
          {{ sending ? '发送中…' : '▶ 发送' }}
        </button>
        <button type="button" class="btn soft" aria-label="循环运行" :disabled="busy || importing || !address.trim()" @click="emit('openLoop')">↻ 循环运行</button>
        <button type="button" class="btn secondary" :disabled="busy || importing" @click="emit('save')">保存</button>
      </div>

      <div v-if="pasteOpen" class="tree-inline-form">
        <template v-if="pasteDrafts.length">
          <p class="api-muted">识别出多条请求，请选择要填入调试区的一条：</p>
          <div class="api-actions">
            <button v-for="(draft, index) in pasteDrafts" :key="index" type="button" class="btn secondary xs" @click="fillDraft(draft)">
              {{ draft.request.method }} · {{ draft.name }}
            </button>
          </div>
        </template>
        <template v-else>
          <strong style="font-size:12px;">{{ pasteLabels[pastePart] }}</strong>
          <textarea ref="pasteField" v-model="pasteSource" class="textarea" rows="4" maxlength="262144" spellcheck="false" autocomplete="off"
            placeholder="按 Ctrl+V 粘贴后点击识别" @paste="handlePaste($event, pastePart)"></textarea>
        </template>
        <div class="api-actions">
          <button v-if="!pasteDrafts.length" type="button" class="btn primary xs" :disabled="!pasteSource.trim() || importing" @click="inspectPaste(pasteSource, pastePart)">识别并填入</button>
          <button type="button" class="btn secondary xs" @click="closePaste">关闭</button>
        </div>
      </div>

      <StatusMessage :message="editorError || editorNotice" :tone="editorError ? 'error' : 'success'" />
      <datalist :id="variableListId"><option v-for="name in suggestedVariables" :key="name" :value="'{{' + name + '}}'"></option></datalist>
    </div>

    <ApiSplitPane :class="stacked ? 'api-split-v' : 'api-split-h'" storage-key="request" :initial="52" :minimum="30" :maximum="72"
      :stacked="stacked" label="调整请求配置区宽度">
      <template #left>
        <div class="req-panel">
          <div class="sub-tabs" role="group" aria-label="请求配置">
            <button type="button" class="sub-tab" :class="{ active: section === 'params' }" @click="section = 'params'">
              Query <span v-if="tabCounts.params" class="sub-cnt">{{ tabCounts.params }}</span>
            </button>
            <button type="button" class="sub-tab" :class="{ active: section === 'headers' }" @click="section = 'headers'">
              请求头 <span v-if="tabCounts.headers" class="sub-cnt">{{ tabCounts.headers }}</span>
            </button>
            <button type="button" class="sub-tab" :class="{ active: section === 'auth' }" @click="section = 'auth'">
              鉴权 <span v-if="tabCounts.auth" class="sub-cnt">{{ tabCounts.auth }}</span>
            </button>
            <button type="button" class="sub-tab" :class="{ active: section === 'body' }" @click="section = 'body'">
              Body <span v-if="tabCounts.body" class="sub-cnt">{{ tabCounts.body }}</span>
            </button>
            <button type="button" class="sub-tab" :class="{ active: section === 'pre' }" @click="section = 'pre'">
              前置脚本 <span v-if="preScript.trim()" class="sub-cnt">1</span>
            </button>
            <button type="button" class="sub-tab" :class="{ active: section === 'extract' }" @click="section = 'extract'">
              后置提取 <span v-if="tabCounts.extract" class="sub-cnt">{{ tabCounts.extract }}</span>
            </button>
            <button type="button" class="sub-tab" :class="{ active: section === 'temp' }" @click="section = 'temp'">
              接口变量 <span v-if="privateItems.length || tabCounts.temp" class="sub-cnt">{{ privateItems.length + tabCounts.temp }}</span>
            </button>
            <button type="button" class="sub-tab" :class="{ active: section === 'assertions' }" @click="section = 'assertions'">
              断言 <span v-if="tabCounts.assertions" class="sub-cnt">{{ tabCounts.assertions }}</span>
            </button>
          </div>

          <div class="req-panel-body">
            <template v-if="section === 'params'">
              <table class="kv-table">
                <thead>
                  <tr>
                    <th style="width:32px;">启</th>
                    <th>字段名</th>
                    <th v-pre>值（支持 {{变量}}）</th>
                    <th style="width:30px;"></th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(row, index) in query" :key="index">
                    <td><input v-model="row.enabled" type="checkbox" :aria-label="'启用第 ' + (index + 1) + ' 行'" :disabled="busy" /></td>
                    <td><input v-model="row.name" type="text" class="input mono" :aria-label="'参数名 ' + (index + 1)" placeholder="字段名" maxlength="64" :disabled="busy" /></td>
                    <td><input v-model="row.value" type="text" class="input mono" :list="variableListId" :aria-label="'值 ' + (index + 1)" placeholder="值或 {{变量名}}" maxlength="256" :disabled="busy" /></td>
                    <td><button type="button" class="icon-btn xs" :disabled="busy" aria-label="删除行" @click="query.splice(index, 1)">✕</button></td>
                  </tr>
                  <tr v-if="!query.length">
                    <td colspan="4" style="text-align:center;color:var(--text-3);padding:12px;">暂无配置项</td>
                  </tr>
                </tbody>
              </table>
              <div class="api-actions" style="margin-top:8px;">
                <button type="button" class="btn secondary xs" :disabled="busy || query.length >= 24"
                  @click="query.push({ enabled: true, name: '', value: '' })">+ 添加行</button>
              </div>
            </template>

            <template v-else-if="section === 'headers'">
              <div class="api-stack">
                <div style="display:grid;gap:6px;padding-bottom:10px;border-bottom:1px solid var(--border);">
                  <div class="api-section-heading">
                    <strong style="font-size:12px;">继承的公共请求头（全局 / 项目 / 模块）</strong>
                    <button type="button" class="btn soft xs" :disabled="busy" @click="emit('openPool', 'headers')">管理公共请求头 ↗</button>
                  </div>
                  <table v-if="inheritedList.length" class="kv-table">
                    <thead>
                      <tr>
                        <th style="width:32px;">启</th>
                        <th style="width:62px;">来源</th>
                        <th>字段名</th>
                        <th v-pre>值（支持 {{变量}}）</th>
                        <th style="width:106px;">状态</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="item in inheritedList" :key="item.id" :style="{ opacity: isInheritedEnabled(item.name) && !ownActiveHeaderNames.has(item.name.toLowerCase()) ? 1 : 0.6 }">
                        <td>
                          <input type="checkbox" :checked="isInheritedEnabled(item.name)" :disabled="busy"
                            :aria-label="'启用继承请求头 ' + item.name"
                            @change="toggleInheritedHeader(item.name, ($event.target as HTMLInputElement).checked)" />
                        </td>
                        <td><span class="scope-tag" :class="'sc-' + item.scope_type">{{ scopeLabels[item.scope_type] }}</span></td>
                        <td class="mono" :style="{ textDecoration: isInheritedEnabled(item.name) ? 'none' : 'line-through' }">{{ item.name }}</td>
                        <td class="mono" style="word-break:break-all;" :title="item.description || item.value">{{ item.value }}</td>
                        <td style="font-size:11px;white-space:nowrap;">
                          <span v-if="!isInheritedEnabled(item.name)" style="color:var(--err-fg);">本接口已禁用</span>
                          <span v-else-if="ownActiveHeaderNames.has(item.name.toLowerCase())" style="color:var(--warn-fg);">已被本接口覆盖</span>
                          <span v-else style="color:var(--ok-fg);">自动生效</span>
                        </td>
                      </tr>
                    </tbody>
                  </table>
                  <p v-else class="api-muted">当前层级暂无公共请求头，点右侧可按全局、项目或模块统一配置。</p>
                </div>

                <strong style="font-size:12px;">本接口请求头（同名时优先覆盖上方继承项）</strong>
                <table class="kv-table">
                  <thead>
                    <tr>
                      <th style="width:32px;">启</th>
                      <th>字段名</th>
                      <th v-pre>值（支持 {{变量}}）</th>
                      <th style="width:30px;"></th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="(row, index) in headers" :key="index">
                      <td><input v-model="row.enabled" type="checkbox" :aria-label="'启用第 ' + (index + 1) + ' 行'" :disabled="busy" /></td>
                      <td><input v-model="row.name" type="text" class="input mono" :aria-label="'请求头名 ' + (index + 1)" placeholder="字段名" maxlength="64" :disabled="busy" /></td>
                      <td><input v-model="row.value" type="text" class="input mono" :list="variableListId" :aria-label="'值 ' + (index + 1)" placeholder="值或 {{变量名}}" maxlength="2048" :disabled="busy" /></td>
                      <td><button type="button" class="icon-btn xs" :disabled="busy" aria-label="删除行" @click="headers.splice(index, 1)">✕</button></td>
                    </tr>
                    <tr v-if="!headers.length">
                      <td colspan="4" style="text-align:center;color:var(--text-3);padding:10px;">暂无本接口专属请求头</td>
                    </tr>
                  </tbody>
                </table>
                <div class="api-actions">
                  <button type="button" class="btn secondary xs" :disabled="busy || headers.length >= 24"
                    @click="headers.push({ enabled: true, name: '', value: '' })">+ 添加行</button>
                  <button type="button" class="btn secondary xs" :disabled="busy"
                    @click="pasteFromClipboard('headers')">粘贴导入请求头</button>
                </div>
              </div>
            </template>

            <template v-else-if="section === 'auth'">
              <div class="api-stack" style="max-width:520px;">
                <div class="segmented" style="justify-self:start;">
                  <button type="button" :class="{ active: authKind === 'none' }" @click="authKind = 'none'">无鉴权</button>
                  <button type="button" :class="{ active: authKind === 'bearer' }" @click="authKind = 'bearer'">Bearer 令牌</button>
                  <button type="button" :class="{ active: authKind === 'basic' }" @click="authKind = 'basic'">基础鉴权</button>
                  <button type="button" :class="{ active: authKind === 'api_key' }" @click="authKind = 'api_key'">API Key</button>
                </div>
                <p v-if="authKind === 'none'" class="api-muted">当前请求不自动附加鉴权请求头。</p>
                <label v-else-if="authKind === 'bearer'" class="field">
                  令牌值（支持 {{ '\{\{auth_token\}\}' }}）
                  <input v-model="authValue" class="input sm mono" :list="variableListId" maxlength="2048" placeholder="直接粘贴 Token 或引用变量" :disabled="busy" />
                </label>
                <div v-else-if="authKind === 'basic'" class="form-2">
                  <label class="field">用户名<input v-model="username" class="input sm" :list="variableListId" maxlength="2048" placeholder="用户名或变量" :disabled="busy" /></label>
                  <label class="field">密码<input v-model="password" class="input sm" :list="variableListId" maxlength="2048" placeholder="密码或变量" :disabled="busy" /></label>
                </div>
                <div v-else class="form-2">
                  <label class="field">请求头名称<input v-model="authName" class="input sm mono" maxlength="64" placeholder="X-API-Key" :disabled="busy" /></label>
                  <label class="field">密钥值<input v-model="authValue" class="input sm mono" :list="variableListId" maxlength="2048" placeholder="值或变量" :disabled="busy" /></label>
                </div>

                <div style="margin-top:4px;">
                  <strong style="font-size:12px;display:block;margin-bottom:6px;">Cookie 设置</strong>
                  <table v-if="cookies.length" class="kv-table">
                    <thead><tr><th style="width:32px;">启</th><th>Cookie 名</th><th>值或变量</th><th style="width:30px;"></th></tr></thead>
                    <tbody>
                      <tr v-for="(item, index) in cookies" :key="index">
                        <td><input v-model="item.enabled" type="checkbox" :disabled="busy" /></td>
                        <td><input v-model="item.name" type="text" class="input mono" maxlength="64" placeholder="session_id" :disabled="busy" /></td>
                        <td><input v-model="item.value" type="text" class="input mono" :list="variableListId" maxlength="2048" placeholder="值或 {{cookie}}" :disabled="busy" /></td>
                        <td><button type="button" class="icon-btn xs" :disabled="busy" @click="cookies.splice(index, 1)">✕</button></td>
                      </tr>
                    </tbody>
                  </table>
                  <button type="button" class="btn secondary xs" style="margin-top:6px;" :disabled="busy || cookies.length >= 6"
                    @click="cookies.push({ enabled: true, name: '', value: '' })">+ 添加 Cookie</button>
                </div>
              </div>
            </template>

            <template v-else-if="section === 'body'">
              <p v-if="readOnlyMethod" class="wb-no-body">当前请求方法不携带请求体。</p>
              <template v-else>
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px;">
                  <div class="segmented">
                    <button type="button" :class="{ active: bodyMode === 'none' }" @click="bodyMode = 'none'">无</button>
                    <button type="button" :class="{ active: bodyMode === 'json' }" @click="bodyMode = 'json'">JSON</button>
                    <button type="button" :class="{ active: bodyMode === 'form' || bodyMode === 'multipart' }" @click="bodyMode = 'form'">表单</button>
                    <button type="button" :class="{ active: bodyMode === 'raw' }" @click="bodyMode = 'raw'">纯文本</button>
                  </div>
                  <div v-if="bodyMode === 'json'" class="api-actions">
                    <ApiVariableMenu :items="variableChoices" label="向请求体插入变量" :disabled="busy" @insert="insertVariable($event, 'body')" />
                    <button type="button" class="btn secondary xs" :disabled="busy" @click="formatJson">格式化 JSON</button>
                  </div>
                </div>

                <p v-if="bodyMode === 'none'" class="wb-no-body">当前请求不携带请求体。</p>
                <template v-else-if="bodyMode === 'json' || bodyMode === 'raw'">
                  <select v-if="bodyMode === 'raw'" v-model="contentType" class="select sm" style="width:190px;margin-bottom:8px;" :disabled="busy">
                    <option>text/plain</option><option>application/json</option><option>application/xml</option><option>application/octet-stream</option>
                  </select>
                  <div v-if="bodyMode === 'json' && jsonFieldOpen" class="tree-inline-form" @keydown.enter.prevent="addJsonField">
                    <div class="form-2">
                      <label class="field">JSON 字段名<input v-model="jsonFieldName" class="input sm mono" maxlength="128" :disabled="busy"></label>
                      <label class="field">JSON 字段值<input v-model="jsonFieldValue" class="input sm mono" maxlength="2048" :disabled="busy"></label>
                    </div>
                    <button type="button" class="btn secondary xs api-fit" :disabled="busy || !jsonFieldName.trim()" @click="addJsonField">加入请求体</button>
                  </div>
                  <textarea ref="bodyField" v-model="body" class="code-editor" aria-label="请求体" :rows="bodyMode === 'json' ? 9 : 8"
                    maxlength="12000" spellcheck="false" autocomplete="off" @paste="bodyMode === 'json' && handlePaste($event, 'body')"
                    :disabled="busy" :placeholder="bodyMode === 'json' ? '输入 JSON 请求体，支持 {{变量名}}' : '可输入纯文本或用于异常测试的畸形 JSON...'"></textarea>
                </template>
                <template v-else>
                  <table class="kv-table">
                    <thead><tr><th style="width:32px;">启</th><th>字段名</th><th>值</th><th style="width:30px;"></th></tr></thead>
                    <tbody>
                      <tr v-for="(item, index) in form" :key="index">
                        <td><input v-model="item.enabled" type="checkbox" :disabled="busy" /></td>
                        <td><input v-model="item.name" type="text" class="input mono" maxlength="64" placeholder="字段名" :disabled="busy" /></td>
                        <td><input v-model="item.value" type="text" class="input mono" :list="variableListId" maxlength="256" placeholder="值或 {{变量名}}" :disabled="busy" /></td>
                        <td><button type="button" class="icon-btn xs" :disabled="busy" @click="form.splice(index, 1)">✕</button></td>
                      </tr>
                    </tbody>
                  </table>
                  <div class="api-actions" style="margin-top:8px;">
                    <button type="button" class="btn secondary xs" :disabled="busy || form.length >= 24"
                      @click="form.push({ enabled: true, name: '', value: '' })">+ 添加表单项</button>
                  </div>
                  <div v-if="bodyMode === 'multipart'" class="form-2" style="margin-top:10px;">
                    <label class="field">文件字段名<input v-model="uploadField" class="input sm mono" maxlength="64" :disabled="busy" /></label>
                    <label class="field">上传文件（≤24KB）<input type="file" :disabled="busy || uploads.length >= 2" @change="addUpload" /></label>
                  </div>
                  <div v-for="(file, index) in uploads" :key="index" class="api-actions" style="margin-top:6px;">
                    <span class="pill neutral">{{ file.name }} · {{ file.filename }}</span>
                    <button type="button" class="btn secondary xs" :disabled="busy" @click="uploads = uploads.filter((_, i) => i !== index)">移除</button>
                  </div>
                </template>
              </template>
            </template>

            <template v-else-if="section === 'pre'">
              <div class="api-actions" style="margin-bottom:8px;">
                <span class="api-muted">快捷插入 Python 模板：</span>
                <button v-for="item in scriptTemplates" :key="item.name" class="btn secondary xs" type="button" :disabled="busy"
                  @click="insertScript(item.code)">+ {{ item.name }}</button>
              </div>
              <textarea v-model="preScript" class="code-editor" rows="7" maxlength="4096" spellcheck="false" :disabled="busy"
                aria-label="前置脚本" placeholder="# 通过 vars['key'] = value 写入当前请求上下文（受限沙箱执行，超时 3 秒）"></textarea>
            </template>

            <template v-else-if="section === 'extract'">
              <p class="api-muted" style="margin-bottom:7px;">提取结果默认<strong>明文可见</strong>，自动记录来源接口路径，可在变量池中追溯定位。</p>
              <table class="kv-table">
                <thead>
                  <tr>
                    <th style="width:28px;">启</th>
                    <th style="width:22%;">变量名</th>
                    <th style="width:108px;">来源</th>
                    <th>提取表达式</th>
                    <th style="width:52px;">明文</th>
                    <th style="width:52px;">敏感</th>
                    <th style="width:28px;"></th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(rule, index) in extract" :key="index">
                    <td><input v-model="rule.enabled" type="checkbox" :disabled="busy" /></td>
                    <td><input v-model="rule.name" type="text" class="input mono" maxlength="32" :aria-label="'提取变量名 ' + (index + 1)" placeholder="auth_token" :disabled="busy" /></td>
                    <td>
                      <select v-model="rule.source" class="select" :disabled="busy" :aria-label="'提取来源 ' + (index + 1)">
                        <option value="json">JSONPath</option>
                        <option value="regex">正则</option>
                        <option value="header">响应头</option>
                      </select>
                    </td>
                    <td>
                      <div style="display:flex;gap:4px;">
                        <input v-model="rule.field" type="text" class="input mono" maxlength="128" :aria-label="'提取表达式 ' + (index + 1)"
                          :placeholder="rule.source === 'json' ? '$.data.token' : rule.source === 'header' ? 'Location' : 'id=(\\d+)'" :disabled="busy" />
                        <input v-if="rule.source === 'regex'" v-model.number="rule.group" class="input" style="width:54px;" type="number" min="0" max="16" aria-label="捕获组" :disabled="busy" />
                      </div>
                    </td>
                    <td style="text-align:center;"><input v-model="rule.visible" type="checkbox" :disabled="busy" aria-label="明文可见" /></td>
                    <td style="text-align:center;"><input v-model="rule.secret" type="checkbox" :disabled="busy" aria-label="标记敏感" /></td>
                    <td><button type="button" class="icon-btn xs" :disabled="busy" @click="extract.splice(index, 1)">✕</button></td>
                  </tr>
                  <tr v-if="!extract.length">
                    <td colspan="7" style="text-align:center;color:var(--text-3);padding:12px;">暂无提取规则，业务流程的后续步骤可直接引用提取变量</td>
                  </tr>
                </tbody>
              </table>
              <div style="margin-top:8px;">
                <button type="button" class="btn secondary xs" :disabled="busy || extract.length >= 12"
                  @click="extract.push({ enabled: true, name: '', source: 'json', field: '', secret: false, visible: true })">+ 添加提取规则</button>
              </div>
            </template>

            <template v-else-if="section === 'assertions'">
              <table class="kv-table">
                <thead>
                  <tr>
                    <th style="width:28px;">启</th>
                    <th style="width:112px;">类型</th>
                    <th>字段路径</th>
                    <th style="width:82px;">比较</th>
                    <th>期望值</th>
                    <th style="width:28px;"></th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(rule, index) in rules" :key="index">
                    <td><input v-model="rule.enabled" type="checkbox" :disabled="busy" /></td>
                    <td>
                      <select v-model="rule.kind" class="select" :disabled="busy" :aria-label="'断言类型 ' + (index + 1)">
                        <option value="status">状态码</option>
                        <option value="json_field">JSON 字段</option>
                        <option value="text">包含文本</option>
                        <option value="duration">耗时(ms)</option>
                      </select>
                    </td>
                    <td>
                      <input v-if="rule.kind === 'json_field'" v-model="rule.field" type="text" class="input mono" maxlength="128" :aria-label="'断言字段 ' + (index + 1)" placeholder="如 $.data.code" :disabled="busy" />
                      <span v-else class="api-muted">{{ rule.kind === 'status' ? 'HTTP 状态码' : rule.kind === 'duration' ? '响应耗时' : '响应正文' }}</span>
                    </td>
                    <td>
                      <select v-if="rule.kind === 'status' || rule.kind === 'json_field'" v-model="rule.operator" class="select mono" :disabled="busy">
                        <option value="eq">==</option>
                        <option value="ne">!=</option>
                        <option v-if="rule.kind === 'json_field'" value="lte"><=</option>
                        <option v-if="rule.kind === 'json_field'" value="contains">包含</option>
                      </select>
                      <span v-else class="api-muted">{{ rule.kind === 'duration' ? '<=' : '包含' }}</span>
                    </td>
                    <td><input v-model="rule.expected" type="text" class="input mono" maxlength="256" :aria-label="'断言期望值 ' + (index + 1)" :placeholder="expectedPlaceholder(rule.kind)" :disabled="busy" /></td>
                    <td><button type="button" class="icon-btn xs" :disabled="busy" @click="rules.splice(index, 1)">✕</button></td>
                  </tr>
                  <tr v-if="!rules.length">
                    <td colspan="6" style="text-align:center;color:var(--text-3);padding:12px;">暂无断言规则（未配置时 4xx/5xx 自动判为失败）</td>
                  </tr>
                </tbody>
              </table>
              <div style="margin-top:8px;">
                <button type="button" class="btn secondary xs" :disabled="busy || rules.length >= 16"
                  @click="rules.push({ enabled: true, kind: 'json_field', field: '$.code', expected: '0', operator: 'eq' })">+ 添加断言</button>
              </div>
            </template>

            <template v-else>
              <div class="api-stack">
                <div class="api-section-heading">
                  <strong style="font-size:12px;">单接口私有变量（仅当前接口可用，覆盖模块/项目/全局同名）</strong>
                  <button v-if="caseId" class="btn soft xs" type="button" @click="emit('openPool', 'fixed')">在变量池中管理 ↗</button>
                </div>
                <div v-if="caseId" class="api-stack wb-private-vars">
                  <div class="api-actions">
                    <input v-model="privateName" class="input sm mono" style="flex:1;" maxlength="32" aria-label="私有变量名" placeholder="变量名，如 mock_code" :disabled="savingPrivate || busy">
                    <input v-model="privateValue" class="input sm mono" style="flex:1.2;" :type="privateSecret ? 'password' : 'text'" maxlength="1024" aria-label="私有变量值" placeholder="固定值" :disabled="savingPrivate || busy">
                    <label class="api-inline-check"><input v-model="privateSecret" type="checkbox">敏感</label>
                    <button class="btn primary sm" type="button" :disabled="savingPrivate || busy || !privateName.trim()" @click="changePrivate()">+ 添加</button>
                  </div>
                  <table class="kv-table">
                    <thead><tr><th>变量名</th><th>当前值</th><th>说明</th><th style="width:30px;"></th></tr></thead>
                    <tbody>
                      <tr v-for="item in privateItems" :key="item.id ?? item.name">
                        <td class="mono" style="font-weight:700;color:var(--primary);" v-text="'{{' + item.name + '}}'"></td>
                        <td class="mono">{{ item.secret ? '••••' : item.source_type === 'fixed' ? item.value : '运行时生成' }}</td>
                        <td class="api-muted">{{ item.description }}</td>
                        <td><button class="icon-btn xs" type="button" :disabled="savingPrivate || busy" :aria-label="'删除变量 ' + item.name" @click="changePrivate(item)">✕</button></td>
                      </tr>
                      <tr v-if="!privateItems.length">
                        <td colspan="4" style="text-align:center;color:var(--text-3);padding:10px;">暂无单接口私有变量</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <p v-else class="api-muted">保存当前接口后即可添加接口私有变量。</p>

                <strong class="wb-temp-heading" style="font-size:12px;">本次调试临时覆写（仅当前发送生效，优先级最高）</strong>
                <table class="kv-table">
                  <thead><tr><th style="width:32px;">启</th><th>变量名</th><th>临时覆盖值</th><th style="width:30px;"></th></tr></thead>
                  <tbody>
                    <tr v-for="(item, index) in temporary" :key="index">
                      <td><input v-model="item.enabled" type="checkbox" :disabled="busy" /></td>
                      <td><input v-model="item.name" type="text" class="input mono" maxlength="32" placeholder="order_id" :disabled="busy" /></td>
                      <td><input v-model="item.value" type="text" class="input mono" maxlength="1024" placeholder="1001" :disabled="busy" /></td>
                      <td><button type="button" class="icon-btn xs" :disabled="busy" @click="temporary.splice(index, 1)">✕</button></td>
                    </tr>
                    <tr v-if="!temporary.length">
                      <td colspan="4" style="text-align:center;color:var(--text-3);padding:10px;">暂无临时覆写变量</td>
                    </tr>
                  </tbody>
                </table>
                <div>
                  <button type="button" class="btn secondary xs" :disabled="busy || temporary.length >= 24"
                    @click="temporary.push({ enabled: true, name: '', value: '' })">+ 添加临时覆写</button>
                </div>
              </div>
            </template>
          </div>
        </div>
      </template>
      <template #right>
        <div class="resp-panel"><slot name="response" /></div>
      </template>
    </ApiSplitPane>
  </form>
</template>
