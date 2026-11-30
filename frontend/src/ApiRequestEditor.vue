<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, useId, watch } from 'vue'
import { ClipboardPaste, Copy, Download, GitBranch, Plus, Save, Send, Sparkles, Trash2, X } from '@lucide/vue'
import { ApiError, describeError } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'
import {
  apiWrite, detectImportFormat, fieldPath, methods, parseRequestAddress, parseScalarInput,
  type Assertion, type Auth, type BodyMode, type Collection, type DataRow, type Extraction,
  type Folder, type ImportDraft, type JsonValue, type Method, type Operator, type Pair,
  type Target, type WorkspaceRequest,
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
  targets: Target[]
  environmentTarget?: Target
  variableNames: string[]
  resolvedVars: Record<string, string>
  chainVariables?: string[]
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

const section = ref<'params' | 'headers' | 'auth' | 'body' | 'extract' | 'assertions' | 'temp'>('body')
const targetId = ref('unconfigured')
const method = ref<Method>('GET')
const address = ref('')
let committedAddress = ''
let editorVersion = 0
const timeoutMs = ref(5000)
const query = ref<EditablePair[]>([])
const headers = ref<EditablePair[]>([])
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

const localVarMap = computed(() => {
  const merged: Record<string, string> = { ...props.resolvedVars }
  for (const row of temporary.value) {
    if (row.enabled && row.name.trim()) merged[row.name.trim()] = row.value
  }
  return merged
})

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
  headers: headers.value.filter(r => r.enabled && r.name.trim()).length,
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
    notice = req.headers.length ? '已填入请求头。' : '已在「Auth」中填入认证方式。'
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
    // 浏览器未授权直接读取剪贴板时，展开手动粘贴框。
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
  catch { throw new Error('请求体或断言中的 JSON 格式无效（请检查英文双引号与逗号）。') }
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
      username: authInput(username.value, 'Basic Auth 用户名'),
      password: authInput(password.value, 'Basic Auth 密码'),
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
  if (enabled.some(item => !item.name && item.value !== '')) throw new Error('请填写已启用参数或请求头的 Key 名称。')
  return enabled.filter(item => item.name)
}

function readVariables(): DataRow {
  const entries = activePairs(temporary.value)
  const names = entries.map(item => item.name)
  if (new Set(names).size !== names.length || names.some(name => !/^[A-Za-z_][A-Za-z0-9_]{0,31}$/.test(name))) {
    throw new Error('临时变量名称需以字母或下划线开头且唯一。')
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
  const input = applyAddress(address.value)
  if (input.notice) editorNotice.value = input.notice
  const mode = readOnlyMethod.value ? 'none' : bodyMode.value
  return {
    target_id: targetId.value, origin: input.origin, method: method.value, path: input.path, timeout_ms: Number(timeoutMs.value),
    query: activePairs(query.value), headers: activePairs(headers.value), auth: selectAuth(),
    cookies: activePairs(cookies.value).map(item => ({ name: item.name, value: authInput(item.value, 'Cookie 值') })),
    body_mode: mode, json_body: mode === 'json' && body.value.trim() ? parseJson(body.value) : null,
    form_body: mode === 'form' || mode === 'multipart' ? activePairs(form.value) : [],
    files: mode === 'multipart' ? uploads.value : [],
    raw_body: mode === 'raw' ? body.value : '', raw_content_type: contentType.value,
    assertions: prepareAssertions(),
    extract: extract.value.filter(item => item.enabled && item.name.trim()).map(item => ({
      name: item.name.trim(),
      source: item.source,
      field: item.source === 'json' ? fieldPath(item.field) : item.field.trim(),
      secret: item.secret,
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
  timeoutMs.value = request.timeout_ms ?? 5000
  query.value = request.query.map(item => ({ enabled: true, ...item }))
  headers.value = request.headers.map(item => ({ enabled: true, ...item }))
  cookies.value = request.cookies?.map(item => ({ enabled: true, ...item })) ?? []
  loadAuth(request.auth)
  loadBody(request)
  extract.value = request.extract?.map(item => ({ enabled: true, ...item })) ?? []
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
const jsonBodyPlaceholder = '{\n  "username": "demo",\n  "password": "123456"\n}'

function expectedPlaceholder(kind: Assertion['kind']) {
  if (kind === 'status') return '200'
  if (kind === 'json_field') return '0 或 "ok"'
  return '期望内容'
}
loadRequest(props.initialRequest)
if (props.showBody && bodyMode.value !== 'none') section.value = 'body'
editorNotice.value = props.initialNotice ?? ''

watch([targetId, method, address, timeoutMs, query, headers, cookies, form, uploads, authKind, authName, authValue,
  username, password, bodyMode, body, contentType, rules, extract], () => emit('change', method.value), { deep: true })

defineExpose({ readRequest, readVariables })
</script>

<template>
  <form @submit.prevent="submitRequest">
    <div class="req-top">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <input class="req-name-input" :value="title" maxlength="80" placeholder="给这个接口起个名字（例如：登录获取 Token）"
          :disabled="busy" @input="emit('update:title', ($event.target as HTMLInputElement).value)" />
        <select :value="collectionId ?? ''" aria-label="所属集合" style="width:130px;min-height:28px;" :disabled="busy" @change="updateCollection">
          <option value="">未归类</option>
          <option v-for="col in collections" :key="col.id" :value="col.id">{{ col.name }}</option>
        </select>
        <select v-if="collectionId !== null && availableFolders.length" :value="folderId ?? ''" aria-label="所属目录" style="width:120px;min-height:28px;" :disabled="busy" @change="updateFolder">
          <option value="">集合根目录</option>
          <option v-for="f in availableFolders" :key="f.id" :value="f.id">{{ f.name }}</option>
        </select>
        <button type="button" class="api-btn secondary xs" :disabled="busy" title="把当前请求加入多步骤自动化链路" @click="emit('addToChain')">
          <GitBranch :size="13" aria-hidden="true" /> 加入链路
        </button>
        <button type="button" class="api-btn secondary xs" :disabled="busy" title="粘贴 URL / cURL / 浏览器请求自动填充" @click="pasteFromClipboard('request')">
          <ClipboardPaste :size="13" aria-hidden="true" /> {{ importing ? '识别中…' : '粘贴 cURL' }}
        </button>
        <button v-if="caseId" type="button" class="api-icon-sm" title="复制为新接口" :disabled="busy" @click="emit('duplicate')"><Copy :size="13" /></button>
        <button v-if="caseId" type="button" class="api-icon-sm" title="导出 Pytest 脚本" :disabled="busy" @click="emit('exportPytest')"><Download :size="13" /></button>
        <button v-if="caseId" type="button" class="api-icon-sm api-danger" title="删除当前用例" :disabled="busy" @click="emit('remove')"><Trash2 :size="13" /></button>
      </div>

      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">
        <div class="url-bar">
          <select :value="method" aria-label="请求方法" :disabled="busy || importing" @change="replaceMethod">
            <option v-for="option in methods" :key="option">{{ option }}</option>
          </select>
          <input v-model="address" class="mono" maxlength="8192" placeholder="http://127.0.0.1:8080/api/v1/auth/login/"
            spellcheck="false" autocomplete="off" required :disabled="busy || importing"
            @blur="finishAddress" @paste="handlePaste($event, 'request')" />
        </div>
        <button type="submit" class="api-btn primary" :disabled="busy || importing || !address.trim()">
          <Send :size="14" aria-hidden="true" /> {{ sending ? '发送中…' : '发送' }}
        </button>
        <button type="button" class="api-btn secondary" :disabled="busy || importing" @click="emit('save')">
          <Save :size="14" aria-hidden="true" /> 保存
        </button>
        <button type="button" class="api-btn soft" :disabled="busy || importing" @click="emit('openAi')">
          <Sparkles :size="14" aria-hidden="true" /> AI 生成用例
        </button>
      </div>

      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;font-size:11.5px;color:var(--subtle);">
        <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;flex:1;">
          解析预览：<code class="mono" style="color:var(--blue);">{{ previewUrl }}</code>
        </span>
        <div style="display:flex;align-items:center;gap:8px;flex-shrink:0;">
          <label style="display:inline-flex;align-items:center;gap:4px;">
            超时(ms)
            <input v-model.number="timeoutMs" type="number" min="250" max="30000" step="100" style="width:74px;min-height:24px;padding:1px 6px;" :disabled="busy" />
          </label>
          <select v-if="targets.length" :value="targetId" aria-label="授权目标" style="width:130px;min-height:24px;padding:1px 6px;" :disabled="busy" @change="useTarget(($event.target as HTMLSelectElement).value)">
            <option value="unconfigured">直接按 URL 发送</option>
            <option v-for="t in targets" :key="t.id" :value="t.id">{{ t.name }}</option>
          </select>
        </div>
      </div>

      <p v-if="chainVariables?.length" style="font-size:11.5px;color:var(--muted);">
        链路可用变量：<code v-for="name in chainVariables" :key="name" class="api-inline-code" v-text="'{{' + name + '}}'"></code>
      </p>

      <div v-if="pasteOpen" class="tree-inline-form">
        <template v-if="pasteDrafts.length">
          <p style="font-size:12px;color:var(--muted);">识别出多条请求，请选择要填入调试区的一条：</p>
          <div style="display:flex;flex-wrap:wrap;gap:6px;">
            <button v-for="(draft, index) in pasteDrafts" :key="index" type="button" class="api-btn secondary xs" @click="fillDraft(draft)">
              {{ draft.request.method }} · {{ draft.name }}
            </button>
          </div>
        </template>
        <template v-else>
          <strong style="font-size:12px;">{{ pasteLabels[pastePart] }}</strong>
          <textarea ref="pasteField" v-model="pasteSource" rows="4" maxlength="262144" spellcheck="false" autocomplete="off"
            placeholder="按 Ctrl+V 粘贴后点击识别" @paste="handlePaste($event, pastePart)"></textarea>
        </template>
        <div class="api-actions">
          <button v-if="!pasteDrafts.length" type="button" class="api-btn primary xs" :disabled="!pasteSource.trim() || importing" @click="inspectPaste(pasteSource, pastePart)">识别并填入</button>
          <button type="button" class="api-btn secondary xs" @click="closePaste">关闭</button>
        </div>
      </div>

      <StatusMessage :message="editorError || editorNotice" :tone="editorError ? 'error' : 'success'" />
      <datalist :id="variableListId"><option v-for="name in suggestedVariables" :key="name" :value="'{{' + name + '}}'"></option></datalist>
    </div>

    <div class="sub-tabs" role="group" aria-label="请求配置">
      <button type="button" class="sub-tab" :class="{ active: section === 'params' }" @click="section = 'params'">
        Params <span v-if="tabCounts.params" class="sub-cnt">{{ tabCounts.params }}</span>
      </button>
      <button type="button" class="sub-tab" :class="{ active: section === 'headers' }" @click="section = 'headers'">
        Headers <span v-if="tabCounts.headers" class="sub-cnt">{{ tabCounts.headers }}</span>
      </button>
      <button type="button" class="sub-tab" :class="{ active: section === 'auth' }" @click="section = 'auth'">
        Auth <span v-if="tabCounts.auth" class="sub-cnt">{{ tabCounts.auth }}</span>
      </button>
      <button type="button" class="sub-tab" :class="{ active: section === 'body' }" @click="section = 'body'">
        Body <span v-if="tabCounts.body" class="sub-cnt">{{ tabCounts.body }}</span>
      </button>
      <button type="button" class="sub-tab" :class="{ active: section === 'extract' }" @click="section = 'extract'">
        后置提取 <span v-if="tabCounts.extract" class="sub-cnt">{{ tabCounts.extract }}</span>
      </button>
      <button type="button" class="sub-tab" :class="{ active: section === 'assertions' }" @click="section = 'assertions'">
        响应断言 <span v-if="tabCounts.assertions" class="sub-cnt">{{ tabCounts.assertions }}</span>
      </button>
      <button type="button" class="sub-tab" :class="{ active: section === 'temp' }" @click="section = 'temp'">
        临时变量 <span v-if="tabCounts.temp" class="sub-cnt">{{ tabCounts.temp }}</span>
      </button>
    </div>

    <div class="cfg-body">
      <template v-if="section === 'params' || section === 'headers'">
        <table class="kv-table">
          <thead>
            <tr>
              <th style="width:42px;">启用</th>
              <th style="width:36%;">Key</th>
              <th v-pre>Value（支持 {{变量名}}）</th>
              <th style="width:36px;"></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(row, index) in section === 'params' ? query : headers" :key="index">
              <td><input v-model="row.enabled" type="checkbox" :disabled="busy" /></td>
              <td><input v-model="row.name" type="text" class="mono" placeholder="参数或 Header 名" maxlength="64" :disabled="busy" /></td>
              <td><input v-model="row.value" type="text" class="mono" :list="variableListId" placeholder="值或 {{变量名}}" :maxlength="section === 'params' ? 256 : 2048" :disabled="busy" /></td>
              <td><button type="button" class="api-icon-sm" :disabled="busy" @click="(section === 'params' ? query : headers).splice(index, 1)"><X :size="14" /></button></td>
            </tr>
            <tr v-if="!(section === 'params' ? query : headers).length">
              <td colspan="4" style="text-align:center;color:var(--subtle);padding:12px;">暂无配置行</td>
            </tr>
          </tbody>
        </table>
        <div class="api-actions" style="margin-top:8px;">
          <button type="button" class="api-btn secondary sm" :disabled="busy || (section === 'params' ? query : headers).length >= 24"
            @click="(section === 'params' ? query : headers).push({ enabled: true, name: '', value: '' })">
            <Plus :size="13" /> 添加行
          </button>
          <button v-if="section === 'headers'" type="button" class="api-btn secondary sm" :disabled="busy" @click="pasteFromClipboard('headers')">
            <ClipboardPaste :size="13" /> 粘贴导入请求头
          </button>
        </div>
      </template>

      <template v-else-if="section === 'auth'">
        <div class="api-stack" style="max-width:600px;">
          <div class="segmented" style="justify-self:start;">
            <button type="button" :class="{ active: authKind === 'none' }" @click="authKind = 'none'">No Auth</button>
            <button type="button" :class="{ active: authKind === 'bearer' }" @click="authKind = 'bearer'">Bearer Token</button>
            <button type="button" :class="{ active: authKind === 'basic' }" @click="authKind = 'basic'">Basic Auth</button>
            <button type="button" :class="{ active: authKind === 'api_key' }" @click="authKind = 'api_key'">API Key</button>
          </div>
          <p v-if="authKind === 'none'" class="api-muted">当前请求不附加鉴权请求头。</p>
          <label v-else-if="authKind === 'bearer'" class="field">
            Bearer Token
            <input v-model="authValue" class="mono" :list="variableListId" maxlength="2048" placeholder="直接粘贴 Token 或填写 {{auth_token}}" :disabled="busy" />
          </label>
          <div v-else-if="authKind === 'basic'" class="api-columns">
            <label class="field">Username<input v-model="username" :list="variableListId" maxlength="2048" placeholder="用户名或 {{username}}" :disabled="busy" /></label>
            <label class="field">Password<input v-model="password" :list="variableListId" maxlength="2048" placeholder="密码或 {{password}}" :disabled="busy" /></label>
          </div>
          <div v-else class="api-columns">
            <label class="field">Header Key<input v-model="authName" class="mono" maxlength="64" placeholder="X-API-Key" :disabled="busy" /></label>
            <label class="field">Key Value<input v-model="authValue" class="mono" :list="variableListId" maxlength="2048" placeholder="值或 {{api_key}}" :disabled="busy" /></label>
          </div>
          <p class="api-muted" v-pre>支持直接输入明文凭证调试，也可以引用环境变量或前序接口提取的 {{token}}。</p>

          <div style="margin-top:4px;">
            <strong style="font-size:12px;display:block;margin-bottom:6px;">Cookie</strong>
            <table v-if="cookies.length" class="kv-table">
              <thead><tr><th style="width:42px;">启用</th><th>Cookie 名</th><th>值或变量</th><th style="width:36px;"></th></tr></thead>
              <tbody>
                <tr v-for="(item, index) in cookies" :key="index">
                  <td><input v-model="item.enabled" type="checkbox" :disabled="busy" /></td>
                  <td><input v-model="item.name" type="text" class="mono" maxlength="64" placeholder="session_id" :disabled="busy" /></td>
                  <td><input v-model="item.value" type="text" class="mono" :list="variableListId" maxlength="2048" placeholder="值或 {{cookie}}" :disabled="busy" /></td>
                  <td><button type="button" class="api-icon-sm" :disabled="busy" @click="cookies.splice(index, 1)"><X :size="14" /></button></td>
                </tr>
              </tbody>
            </table>
            <button type="button" class="api-btn secondary sm" style="margin-top:6px;" :disabled="busy || cookies.length >= 6"
              @click="cookies.push({ enabled: true, name: '', value: '' })">
              <Plus :size="13" /> 添加 Cookie
            </button>
          </div>
        </div>
      </template>

      <template v-else-if="section === 'body'">
        <p v-if="readOnlyMethod" class="api-muted">当前方法为 {{ method }}，切换为 POST / PUT / PATCH / DELETE 后可编辑请求体。</p>
        <template v-else>
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px;">
            <div class="segmented">
              <button type="button" :class="{ active: bodyMode === 'none' }" @click="bodyMode = 'none'">none</button>
              <button type="button" :class="{ active: bodyMode === 'json' }" @click="bodyMode = 'json'">JSON</button>
              <button type="button" :class="{ active: bodyMode === 'form' }" @click="bodyMode = 'form'">x-www-form</button>
              <button type="button" :class="{ active: bodyMode === 'multipart' }" @click="bodyMode = 'multipart'">form-data</button>
              <button type="button" :class="{ active: bodyMode === 'raw' }" @click="bodyMode = 'raw'">Raw</button>
            </div>
            <div class="api-actions">
              <button type="button" class="api-btn secondary xs" :disabled="busy" @click="pasteFromClipboard('body')">
                <ClipboardPaste :size="12" /> 粘贴请求体
              </button>
              <button v-if="bodyMode === 'json'" type="button" class="api-btn secondary xs" :disabled="busy" @click="formatJson">格式化 JSON</button>
            </div>
          </div>

          <p v-if="bodyMode === 'none'" class="api-muted" style="padding:8px 0;">此请求不包含 Body。</p>
          <template v-else-if="bodyMode === 'json' || bodyMode === 'raw'">
            <select v-if="bodyMode === 'raw'" v-model="contentType" style="width:200px;margin-bottom:8px;" :disabled="busy">
              <option>text/plain</option><option>application/xml</option><option>application/octet-stream</option>
            </select>
            <textarea v-model="body" class="code-area" rows="7" maxlength="12000" spellcheck="false" autocomplete="off"
              :disabled="busy" :placeholder="bodyMode === 'json' ? jsonBodyPlaceholder : '输入原始请求正文'"></textarea>
          </template>
          <template v-else>
            <table class="kv-table">
              <thead><tr><th style="width:42px;">启用</th><th style="width:36%;">字段 Key</th><th>字段 Value</th><th style="width:36px;"></th></tr></thead>
              <tbody>
                <tr v-for="(item, index) in form" :key="index">
                  <td><input v-model="item.enabled" type="checkbox" :disabled="busy" /></td>
                  <td><input v-model="item.name" type="text" class="mono" maxlength="64" placeholder="字段名" :disabled="busy" /></td>
                  <td><input v-model="item.value" type="text" class="mono" :list="variableListId" maxlength="256" placeholder="值或 {{变量名}}" :disabled="busy" /></td>
                  <td><button type="button" class="api-icon-sm" :disabled="busy" @click="form.splice(index, 1)"><X :size="14" /></button></td>
                </tr>
              </tbody>
            </table>
            <div class="api-actions" style="margin-top:8px;">
              <button type="button" class="api-btn secondary sm" :disabled="busy || form.length >= 24" @click="form.push({ enabled: true, name: '', value: '' })">
                <Plus :size="13" /> 添加表单行
              </button>
            </div>
            <div v-if="bodyMode === 'multipart'" class="api-columns" style="margin-top:10px;">
              <label class="field">文件字段名<input v-model="uploadField" maxlength="64" :disabled="busy" /></label>
              <label class="field">上传文件（≤24KB）<input type="file" :disabled="busy || uploads.length >= 2" @change="addUpload" /></label>
            </div>
            <div v-for="(file, index) in uploads" :key="index" class="api-actions" style="margin-top:6px;">
              <span class="api-pill neutral">{{ file.name }} · {{ file.filename }}</span>
              <button type="button" class="api-btn secondary xs" :disabled="busy" @click="uploads = uploads.filter((_, i) => i !== index)">移除</button>
            </div>
          </template>
        </template>
      </template>

      <template v-else-if="section === 'extract'">
        <table class="kv-table">
          <thead>
            <tr>
              <th style="width:42px;">启用</th>
              <th style="width:22%;">临时变量名</th>
              <th style="width:125px;">提取来源</th>
              <th>表达式（如 $.data.token 或 access）</th>
              <th style="width:68px;">密文</th>
              <th style="width:36px;"></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(rule, index) in extract" :key="index">
              <td><input v-model="rule.enabled" type="checkbox" :disabled="busy" /></td>
              <td><input v-model="rule.name" type="text" class="mono" maxlength="32" placeholder="auth_token" :disabled="busy" /></td>
              <td>
                <select v-model="rule.source" :disabled="busy">
                  <option value="json">Body JSON</option>
                  <option value="header">Response Header</option>
                </select>
              </td>
              <td><input v-model="rule.field" type="text" class="mono" maxlength="128" :placeholder="rule.source === 'json' ? '$.data.token' : 'Set-Cookie'" :disabled="busy" /></td>
              <td><label style="display:inline-flex;align-items:center;gap:4px;font-size:12px;"><input v-model="rule.secret" type="checkbox" :disabled="busy" /> 脱敏</label></td>
              <td><button type="button" class="api-icon-sm" :disabled="busy" @click="extract.splice(index, 1)"><X :size="14" /></button></td>
            </tr>
            <tr v-if="!extract.length">
              <td colspan="6" style="text-align:center;color:var(--subtle);padding:12px;">暂无提取规则（提取的变量会自动写入会话作用域，后续接口可直接引用）</td>
            </tr>
          </tbody>
        </table>
        <button type="button" class="api-btn secondary sm" style="margin-top:8px;" :disabled="busy || extract.length >= 12"
          @click="extract.push({ enabled: true, name: 'auth_token', source: 'json', field: '$.data.token', secret: false })">
          <Plus :size="13" /> 添加提取规则
        </button>
      </template>

      <template v-else-if="section === 'assertions'">
        <table class="kv-table">
          <thead>
            <tr>
              <th style="width:42px;">启用</th>
              <th style="width:125px;">断言目标</th>
              <th style="width:28%;">字段路径</th>
              <th style="width:96px;">比较</th>
              <th>期望值</th>
              <th style="width:36px;"></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(rule, index) in rules" :key="index">
              <td><input v-model="rule.enabled" type="checkbox" :disabled="busy" /></td>
              <td>
                <select v-model="rule.kind" :disabled="busy">
                  <option value="status">HTTP 状态码</option>
                  <option value="json_field">JSONPath</option>
                  <option value="duration">响应耗时(ms)</option>
                  <option value="text">包含文本</option>
                </select>
              </td>
              <td>
                <input v-if="rule.kind === 'json_field'" v-model="rule.field" type="text" class="mono" maxlength="128" placeholder="$.code" :disabled="busy" />
                <span v-else class="mono" style="color:var(--subtle);font-size:11.5px;">{{ rule.kind === 'status' ? 'status_code' : rule.kind === 'duration' ? 'elapsed_ms' : 'body' }}</span>
              </td>
              <td>
                <select v-if="rule.kind === 'status' || rule.kind === 'json_field'" v-model="rule.operator" class="mono" :disabled="busy">
                  <option value="eq">==</option>
                  <option value="ne">!=</option>
                  <option v-if="rule.kind === 'json_field'" value="lte"><=</option>
                  <option v-if="rule.kind === 'json_field'" value="contains">contains</option>
                </select>
                <span v-else class="mono" style="color:var(--subtle);">{{ rule.kind === 'duration' ? '<=' : 'contains' }}</span>
              </td>
              <td><input v-model="rule.expected" type="text" class="mono" maxlength="256" :placeholder="expectedPlaceholder(rule.kind)" :disabled="busy" /></td>
              <td><button type="button" class="api-icon-sm" :disabled="busy" @click="rules.splice(index, 1)"><X :size="14" /></button></td>
            </tr>
            <tr v-if="!rules.length">
              <td colspan="6" style="text-align:center;color:var(--subtle);padding:12px;">未配置自定义断言时，HTTP 4xx/5xx 默认记为失败</td>
            </tr>
          </tbody>
        </table>
        <button type="button" class="api-btn secondary sm" style="margin-top:8px;" :disabled="busy || rules.length >= 16"
          @click="rules.push({ enabled: true, kind: 'json_field', field: '$.code', expected: '0', operator: 'eq' })">
          <Plus :size="13" /> 添加断言
        </button>
      </template>

      <template v-else>
        <table class="kv-table">
          <thead><tr><th style="width:42px;">启用</th><th style="width:36%;">临时变量名</th><th>变量值（优先于环境与会话变量）</th><th style="width:36px;"></th></tr></thead>
          <tbody>
            <tr v-for="(item, index) in temporary" :key="index">
              <td><input v-model="item.enabled" type="checkbox" :disabled="busy" /></td>
              <td><input v-model="item.name" type="text" class="mono" maxlength="32" placeholder="order_id" :disabled="busy" /></td>
              <td><input v-model="item.value" type="text" class="mono" maxlength="1024" placeholder="1001" :disabled="busy" /></td>
              <td><button type="button" class="api-icon-sm" :disabled="busy" @click="temporary.splice(index, 1)"><X :size="14" /></button></td>
            </tr>
            <tr v-if="!temporary.length">
              <td colspan="4" style="text-align:center;color:var(--subtle);padding:12px;">暂无本次请求的临时覆盖变量</td>
            </tr>
          </tbody>
        </table>
        <button type="button" class="api-btn secondary sm" style="margin-top:8px;" :disabled="busy || temporary.length >= 24"
          @click="temporary.push({ enabled: true, name: '', value: '' })">
          <Plus :size="13" /> 添加临时变量
        </button>
      </template>
    </div>
  </form>
</template>