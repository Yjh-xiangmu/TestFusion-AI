<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, useId, watch } from 'vue'
import { ClipboardPaste, Plus, Send, X } from '@lucide/vue'
import { ApiError, describeError } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'
import {
  apiWrite, detectImportFormat, fieldPath, methods, parseRequestAddress, parseScalarInput, type Assertion, type Auth,
  type BodyMode, type DataRow, type Extraction, type ImportDraft, type JsonValue, type Method, type Operator,
  type Pair, type Target, type WorkspaceRequest,
} from './apiWorkspace'

const props = defineProps<{
  targets: Target[]; environmentTarget?: Target; variableNames: string[]; chainVariables?: string[]; busy: boolean
  initialRequest: WorkspaceRequest; initialNotice?: string; showBody?: boolean; publicReadEnabled: boolean
}>()
const emit = defineEmits<{ submit: [publicRead: boolean]; importRequest: [draft: ImportDraft]; change: [method: Method] }>()
const editorId = useId()
const addressHelpId = 'api-address-' + editorId
const variableListId = 'api-variables-' + editorId
const sections = [
  { id: 'params', label: '查询参数' }, { id: 'headers', label: '请求头' }, { id: 'auth', label: '鉴权' },
  { id: 'body', label: '请求体' }, { id: 'assertions', label: '断言' }, { id: 'extract', label: '响应提取' },
  { id: 'temp', label: '临时变量' },
] as const
type RuleEditor = { kind: Assertion['kind']; field: string; expected: string; operator: Operator }
type Upload = NonNullable<WorkspaceRequest['files']>[number]
type PastePart = 'request' | 'headers' | 'body'
const pasteLabels = { request: '粘贴接口请求', headers: '粘贴请求头', body: '粘贴 JSON 请求体' } as const
const section = ref<typeof sections[number]['id']>('params')
const targetId = ref('local-demo')
const method = ref<Method>('GET')
const address = ref('/items/1')
let committedAddress = address.value
let editorVersion = 0
const timeoutMs = ref(5000)
const query = ref<Pair[]>([])
const headers = ref<Pair[]>([])
const cookies = ref<Pair[]>([])
const form = ref<Pair[]>([])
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
const body = ref('{\n  "name": "验收物料"\n}')
const addingField = ref(false)
const fieldName = ref('')
const fieldValue = ref('')
const isArrayBody = computed(() => bodyMode.value === 'json' && body.value.trimStart().startsWith('['))
const contentType = ref<NonNullable<WorkspaceRequest['raw_content_type']>>('text/plain')
const rules = ref<RuleEditor[]>([{ kind: 'status', field: '', expected: '200', operator: 'eq' }])
const extract = ref<Extraction[]>([])
const temporary = ref<Pair[]>([])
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
  if (address.value === committedAddress && targetId.value !== 'unconfigured') return undefined
  return matchingTargets.value.length === 1 ? matchingTargets.value[0] : undefined
})
const suggestedVariables = computed(() => Array.from(new Set([...props.variableNames, ...(props.chainVariables ?? [])])))
const readOnlyMethod = computed(() => ['GET', 'HEAD', 'OPTIONS'].includes(method.value))
const canReadPublic = computed(() => {
  const origin = addressDetails.value?.origin
  return props.publicReadEnabled && !!origin && /^https?:\/\/[^:]+$/.test(origin) &&
    !props.environmentTarget && targetId.value === 'unconfigured' && !matchingTargets.value.length &&
    ['GET', 'HEAD'].includes(method.value)
})

function applyAddress(value: string, replaceQuery = false) {
  const input = parseRequestAddress(value)
  const next = (input.origin ?? '') + input.path
  if (input.query !== undefined || replaceQuery) query.value = input.query ?? []
  if (input.origin) {
    const candidates = props.targets.filter(target => target.origin === input.origin)
    if (!candidates.some(target => target.id === targetId.value) && (next !== committedAddress || targetId.value === 'unconfigured')) {
      targetId.value = candidates.length === 1 ? candidates[0].id : 'unconfigured'
    }
  }
  address.value = committedAddress = next
  return input
}

function finishAddress() {
  if (address.value === committedAddress) return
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
    if (activeTarget.value) { emit('submit', false); return }
    if (canReadPublic.value) { emit('submit', true); return }
    if (!input.origin) throw new Error('请填写完整 URL，或选择已授权的测试目标后使用相对路径。')
    if (props.environmentTarget) throw new Error('当前环境的地址与请求 URL 不同。可在顶部高级设置切回「使用请求中的 URL」。')
    if (matchingTargets.value.length) throw new Error('该地址有可用的已登记目标，请在高级请求设置中选择它。')
    if (!props.publicReadEnabled && ['GET', 'HEAD'].includes(method.value)) {
      throw new Error('当前部署未开启公开地址直接访问。可使用本机启动脚本或选择已授权的目标。')
    }
    throw new Error('该请求需要授权目标。公开地址直接发送支持普通端口的 GET 或 HEAD，协议按 URL 原样使用。')
  } catch (failure) {
    editorError.value = failure instanceof Error ? failure.message : '无法发送请求。'
  }
}

function useTarget(id: string) {
  try {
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
  const request = draft.request
  let notice: string
  if (part === 'headers') {
    const imported = new Set(request.headers.map(item => item.name.toLowerCase()))
    const merged = [...headers.value.filter(item => !imported.has(item.name.trim().toLowerCase())), ...request.headers]
    if (merged.length > 24) throw new Error('最多可保留 24 行请求头，请先整理已有请求头。')
    headers.value = merged
    if (request.auth && request.auth.kind !== 'none') loadAuth(request.auth)
    section.value = 'headers'
    notice = request.headers.length ? '已填入请求头，可继续添加或修改。' :
      request.auth && request.auth.kind !== 'none' ? '已在「鉴权」中填入认证方式。' : '请检查待导入的请求头。'
  } else if (part === 'body') {
    if (readOnlyMethod.value) throw new Error('请选择支持请求体的请求方法。')
    loadBody(request)
    section.value = 'body'
    notice = '已填入请求体，可继续添加或修改字段。'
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
    if (new TextEncoder().encode(text).length > 256 * 1024) throw new Error('粘贴的请求最多 256 KiB。')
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
    editorError.value = failure instanceof ApiError ? describeError(failure) : failure instanceof Error ? failure.message : '无法识别这段请求。'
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
    if (text?.trim()) {
      await inspectPaste(text, part)
      return
    }
  } catch {
    // Keyboard paste still works when the browser declines direct clipboard reads.
  }
  if (version !== editorVersion) return
  pasteOpen.value = true
  await nextTick()
  pasteField.value?.focus()
}

function replaceMethod(event: Event) {
  const next = (event.target as HTMLSelectElement).value as Method
  const input = addressDetails.value
  if (activeTarget.value?.id === 'local-demo' && input && ['/items', '/items/1'].includes(input.path)) {
    if (next === 'POST') {
      address.value = committedAddress = (input.origin ?? '') + '/items'
      if (bodyMode.value === 'none') bodyMode.value = 'json'
      if (!body.value.trim()) body.value = '{\n  "name": "验收物料"\n}'
      if (rules.value.length === 1 && rules.value[0]?.kind === 'status' && rules.value[0].expected === '200') rules.value[0].expected = '201'
    } else if (next === 'GET') {
      address.value = committedAddress = (input.origin ?? '') + '/items/1'
      if (rules.value.length === 1 && rules.value[0]?.kind === 'status' && rules.value[0].expected === '201') rules.value[0].expected = '200'
    }
  }
  method.value = next
}

function parseJson(value: string): JsonValue {
  try {
    return JSON.parse(value) as JsonValue
  } catch {
    throw new Error('请求体或断言中的 JSON 格式无效。')
  }
}

function formatJson() {
  editorError.value = ''
  try {
    body.value = JSON.stringify(parseJson(body.value), null, 2)
  } catch (failure) {
    editorError.value = failure instanceof Error ? failure.message : 'JSON 无法格式化。'
  }
}

function startBodyField() {
  if (bodyMode.value === 'form' || bodyMode.value === 'multipart') {
    if (form.value.length < 24) form.value.push({ name: '', value: '' })
    return
  }
  if (bodyMode.value === 'none') {
    bodyMode.value = 'json'
    body.value = '{}'
  }
  fieldName.value = ''
  fieldValue.value = ''
  addingField.value = true
}

function addJsonField() {
  editorError.value = ''
  try {
    const current = body.value.trim() ? parseJson(body.value) : {}
    let value: JsonValue = fieldValue.value
    try { value = JSON.parse(fieldValue.value) as JsonValue } catch { /* Unquoted text is a string. */ }
    let next: JsonValue
    if (Array.isArray(current)) next = [...current, value]
    else if (current !== null && typeof current === 'object') {
      const name = fieldName.value.trim()
      if (!name) throw new Error('请填写 JSON 字段名。')
      if (Object.hasOwn(current, name)) throw new Error('此字段已存在，可以直接在 JSON 请求体中修改它。')
      next = { ...current, [name]: value }
    } else throw new Error('请先将请求体编辑为 JSON 对象或数组。')
    const updated = JSON.stringify(next, null, 2)
    if (updated.length > 12000) throw new Error('请求体超过编辑区大小限制。')
    body.value = updated
    addingField.value = false
  } catch (failure) {
    editorError.value = failure instanceof Error ? failure.message : '无法添加字段。'
  }
}

function reference(value: string) {
  const name = value.trim()
  if (/^{{[A-Za-z_][A-Za-z0-9_]{0,31}}}$/.test(name)) return name
  if (/^[A-Za-z_][A-Za-z0-9_]{0,31}$/.test(name)) return '{{' + name + '}}'
  throw new Error('鉴权和 Cookie 请填写环境变量名，例如 access_token。')
}

function selectAuth(): Auth {
  if (authKind.value === 'bearer') return { kind: 'bearer', token: reference(authValue.value) }
  if (authKind.value === 'basic') return { kind: 'basic', username: reference(username.value), password: reference(password.value) }
  if (authKind.value === 'api_key') return { kind: 'api_key', name: authName.value.trim(), value: reference(authValue.value) }
  return { kind: 'none' }
}

function pairs(rows: Pair[]) {
  const values = rows.map(item => ({ name: item.name.trim(), value: item.value }))
  if (values.some(item => !item.name && item.value !== '')) throw new Error('请先填写参数或请求头的名称。')
  return values.filter(item => item.name)
}

function readVariables(): DataRow {
  const entries = pairs(temporary.value)
  const names = entries.map(item => item.name)
  if (new Set(names).size !== names.length || names.some(name => !/^[A-Za-z_][A-Za-z0-9_]{0,31}$/.test(name))) {
    throw new Error('临时变量名称需有效且唯一。')
  }
  return Object.fromEntries(entries.map(item => [item.name, parseScalarInput(item.value)]))
}

function prepareAssertions(): Assertion[] {
  return rules.value.map(rule => {
    if (rule.kind === 'text') return { kind: 'text', expected: rule.expected }
    if (rule.kind === 'json_field') return {
      kind: 'json_field', field: fieldPath(rule.field), expected: parseJson(rule.expected), operator: rule.operator,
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
    query: pairs(query.value), headers: pairs(headers.value), auth: selectAuth(),
    cookies: pairs(cookies.value).map(item => ({ ...item, value: reference(item.value) })),
    body_mode: mode, json_body: mode === 'json' && body.value.trim() ? parseJson(body.value) : null,
    form_body: mode === 'form' || mode === 'multipart' ? pairs(form.value) : [],
    files: mode === 'multipart' ? uploads.value : [],
    raw_body: mode === 'raw' ? body.value : '', raw_content_type: contentType.value,
    assertions: prepareAssertions(),
    extract: extract.value.map(item => ({ ...item, name: item.name.trim(),
      field: item.source === 'json' ? fieldPath(item.field) : item.field.trim() })),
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
  form.value = request.form_body?.map(item => ({ ...item })) ?? []
  uploads.value = request.files?.map(item => ({ ...item })) ?? []
  bodyMode.value = request.body_mode ?? (request.json_body === null ? 'none' : 'json')
  body.value = bodyMode.value === 'raw' ? request.raw_body ?? '' : request.json_body === null ? '' : JSON.stringify(request.json_body, null, 2)
  contentType.value = request.raw_content_type ?? 'text/plain'
  addingField.value = false
}

function loadRequest(request: WorkspaceRequest) {
  editorVersion += 1
  targetId.value = request.target_id
  method.value = request.method
  address.value = committedAddress = (request.origin ?? '') + request.path
  timeoutMs.value = request.timeout_ms ?? 5000
  query.value = request.query.map(item => ({ ...item }))
  headers.value = request.headers.map(item => ({ ...item }))
  cookies.value = request.cookies?.map(item => ({ ...item })) ?? []
  loadAuth(request.auth)
  loadBody(request)
  extract.value = request.extract?.map(item => ({ ...item })) ?? []
  rules.value = request.assertions.map(rule => ({
    kind: rule.kind, field: rule.kind === 'json_field' ? rule.field : '',
    expected: rule.kind === 'json_field' ? JSON.stringify(rule.expected) : String(rule.expected),
    operator: 'operator' in rule ? rule.operator ?? 'eq' : 'eq',
  }))
  editorError.value = ''
  editorNotice.value = ''
  closePaste()
  section.value = 'params'
}

async function addUpload(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  editorError.value = ''
  const name = uploadField.value.trim()
  if (!/^[A-Za-z][A-Za-z0-9_.-]{0,63}$/.test(name) || !/^[A-Za-z0-9_. -]{1,100}$/.test(file.name) || file.size > 24 * 1024) {
    editorError.value = '文件字段名需为常规字母标识，文件名可使用字母、数字和常用分隔符，单个文件最多 24 KiB。'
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

loadRequest(props.initialRequest)
if (props.showBody && bodyMode.value !== 'none') section.value = 'body'
editorNotice.value = props.initialNotice ?? ''

watch([targetId, method, address, timeoutMs, query, headers, cookies, form, uploads, authKind, authName, authValue,
  username, password, bodyMode, body, contentType, rules, extract], () => emit('change', method.value), { deep: true })

defineExpose({ readRequest, readVariables })
</script>

<template>
  <form class="surface request-editor" aria-label="接口请求编辑器" @submit.prevent="submitRequest">
    <fieldset :disabled="busy || importing">
      <div class="request-top">
        <label class="field">请求方法
          <select :value="method" @change="replaceMethod"><option v-for="option in methods" :key="option">{{ option }}</option></select>
        </label>
        <label class="field path-field">接口 URL 或路径
          <input v-model="address" maxlength="8192" placeholder="https://api.example.com/items?limit=10"
            :aria-describedby="addressHelpId" spellcheck="false" autocomplete="off" required @blur="finishAddress" @paste="handlePaste($event, 'request')">
        </label>
        <div class="request-actions">
          <button type="button" class="button secondary" @click="pasteFromClipboard('request')">
            <ClipboardPaste :size="15" aria-hidden="true" />{{ importing ? '正在识别…' : '粘贴识别' }}
          </button>
          <button type="submit" class="button primary" :disabled="!address.trim()"><Send :size="15" aria-hidden="true" /> {{ busy ? '正在发送…' : '发送请求' }}</button>
        </div>
      </div>
      <p :id="addressHelpId" class="editor-note">支持完整 URL、浏览器请求及 cURL 粘贴。</p>
      <p v-if="chainVariables?.length" class="editor-note">链路运行时可引用
        <code v-for="name in chainVariables" :key="name" class="api-inline-code" v-text="'{{' + name + '}}'"></code>
      </p>
      <section v-if="pasteOpen" class="paste-panel" :aria-label="pasteLabels[pastePart]">
        <template v-if="pasteDrafts.length">
          <p class="editor-note">请选择要填入调试区的请求。</p>
          <button v-for="(draft, index) in pasteDrafts" :key="index" class="button secondary paste-choice" type="button" @click="fillDraft(draft)">
            {{ draft.request.method }} · {{ draft.name }}
          </button>
        </template>
        <label v-else class="field">{{ pasteLabels[pastePart] }}
          <textarea ref="pasteField" v-model="pasteSource" rows="5" maxlength="262144" spellcheck="false"
            autocomplete="off" placeholder="按 Ctrl+V 粘贴" @paste="handlePaste($event, pastePart)"></textarea>
        </label>
        <div class="request-actions">
          <button v-if="!pasteDrafts.length" class="button primary" type="button" :disabled="!pasteSource.trim()" @click="inspectPaste(pasteSource, pastePart)">识别并填入</button>
          <button class="button secondary" type="button" @click="closePaste">关闭</button>
        </div>
      </section>
      <details class="editor-advanced">
        <summary>高级请求设置</summary>
        <div class="request-settings">
          <label class="field">授权目标
            <select :value="targetId" @change="useTarget(($event.target as HTMLSelectElement).value)">
              <option value="unconfigured">随 URL 匹配</option>
              <option v-if="targetId !== 'unconfigured' && !targets.some(target => target.id === targetId)" :value="targetId">当前目标不可用</option>
              <option v-for="target in targets" :key="target.id" :value="target.id">{{ target.name }}</option>
            </select>
          </label>
          <label class="field">超时（毫秒）<input v-model.number="timeoutMs" type="number" min="250" max="30000" step="1" required></label>
        </div>
        <details v-if="activeTarget" class="editor-note">
          <summary>已授权的请求路径</summary>
          <ul><li v-for="route in activeTarget.routes" :key="route.method + route.path"><code>{{ route.method }} {{ route.path }}</code></li></ul>
        </details>
      </details>
      <div v-if="addressDetails?.origin && environmentTarget && addressDetails.origin !== environmentTarget.origin" class="editor-note">
        当前环境地址为 {{ environmentTarget.origin }}。切换执行环境，或将请求改用此环境的地址。
        <button class="button secondary" type="button" @click="useTarget(environmentTarget?.id ?? 'unconfigured')">使用当前环境地址</button>
      </div>
      <p v-else-if="activeTarget && environmentTarget" class="editor-note">当前测试环境使用 {{ environmentTarget.name }}。</p>
      <p v-else-if="canReadPublic" class="editor-note">直接发送到当前公开 URL。</p>
      <StatusMessage :message="editorError || editorNotice" :tone="editorError ? 'error' : 'success'" />
      <datalist :id="variableListId"><option v-for="name in suggestedVariables" :key="name" :value="name"></option></datalist>
      <div class="editor-tabs" role="group" aria-label="请求配置">
        <button v-for="part in sections" :key="part.id" type="button" :aria-pressed="section === part.id" @click="section = part.id">{{ part.label }}</button>
      </div>
      <section v-if="section === 'params' || section === 'headers'" class="editor-part">
        <p v-if="section === 'params'" class="editor-note" v-text="'没有查询参数时留空即可。路径支持 {{变量名}}，例如 /items/{{item_id}}。'"></p>
        <div v-for="(row, index) in section === 'params' ? query : headers" :key="index" class="pair">
          <input v-model="row.name" :aria-label="(section === 'params' ? '参数名 ' : '请求头名 ') + (index + 1)" placeholder="名称" maxlength="64">
          <input v-model="row.value" :aria-label="'值 ' + (index + 1)" placeholder="值或变量引用" :maxlength="section === 'params' ? 256 : 512">
          <button type="button" class="icon-button" :aria-label="'删除第 ' + (index + 1) + ' 行'" @click="(section === 'params' ? query : headers).splice(index, 1)"><X :size="16" aria-hidden="true" /></button>
        </div>
        <div class="editor-actions">
          <button v-if="section === 'headers'" type="button" class="button secondary" @click="pasteFromClipboard('headers')">
            <ClipboardPaste :size="14" aria-hidden="true" /> 粘贴导入请求头
          </button>
          <button type="button" class="button secondary" :disabled="(section === 'params' ? query : headers).length >= 24" @click="(section === 'params' ? query : headers).push({ name: '', value: '' })">
            <Plus :size="14" aria-hidden="true" /> {{ section === 'params' ? '添加查询参数' : '添加请求头' }}
          </button>
        </div>
      </section>
      <section v-else-if="section === 'auth'" class="editor-part">
        <label class="field">鉴权方式<select v-model="authKind"><option value="none">无鉴权</option><option value="bearer">Bearer Token</option><option value="basic">Basic Auth</option><option value="api_key">API Key</option></select></label>
        <label v-if="authKind === 'api_key'" class="field">鉴权请求头名称<input v-model="authName" maxlength="64"></label>
        <label v-if="authKind === 'bearer' || authKind === 'api_key'" class="field">敏感变量名<input v-model="authValue" :list="variableListId" maxlength="36" autocomplete="off" placeholder="access_token"></label>
        <div v-if="authKind === 'basic'" class="editor-fields">
          <label class="field">用户名变量<input v-model="username" :list="variableListId" maxlength="36"></label>
          <label class="field">密码变量<input v-model="password" :list="variableListId" maxlength="36"></label>
        </div>
        <p class="editor-note">可在「环境与变量」设置敏感值。场景也可提取登录响应里的 Token，再在后续步骤引用。</p>
        <div v-for="(item, index) in cookies" :key="index" class="pair">
          <input v-model="item.name" :aria-label="'Cookie 名称 ' + (index + 1)" maxlength="64" placeholder="Cookie 名称">
          <input v-model="item.value" :aria-label="'Cookie 变量 ' + (index + 1)" :list="variableListId" maxlength="36" placeholder="敏感变量名">
          <button type="button" class="icon-button" :aria-label="'删除 Cookie ' + (index + 1)" @click="cookies.splice(index, 1)"><X :size="16" aria-hidden="true" /></button>
        </div>
        <button type="button" class="button secondary" :disabled="cookies.length >= 6" @click="cookies.push({ name: '', value: '' })">添加 Cookie</button>
      </section>
      <section v-else-if="section === 'body'" class="editor-part">
        <p v-if="readOnlyMethod" class="editor-note">选择 POST、PUT、PATCH 或 DELETE 后即可编辑请求体。</p>
        <template v-else>
          <label class="field">请求体格式<select v-model="bodyMode" @change="addingField = false">
            <option value="none">空</option><option value="json">JSON</option><option value="form">URL 编码表单</option><option value="multipart">Multipart 表单</option><option value="raw">原文</option>
          </select></label>
          <div class="editor-actions">
            <button type="button" class="button secondary" @click="pasteFromClipboard('body')">
              <ClipboardPaste :size="14" aria-hidden="true" /> 粘贴导入请求体
            </button>
            <button v-if="bodyMode !== 'raw'" type="button" class="button secondary" :disabled="(bodyMode === 'form' || bodyMode === 'multipart') && form.length >= 24"
              @click="startBodyField">
              <Plus :size="14" aria-hidden="true" /> {{ isArrayBody ? '添加数组元素' : '添加字段' }}
            </button>
            <button v-if="bodyMode === 'json'" class="button secondary" type="button" @click="formatJson">格式化 JSON</button>
          </div>
          <div v-if="addingField && bodyMode === 'json'" class="paste-panel">
            <div class="editor-fields">
              <label v-if="!isArrayBody" class="field">JSON 字段名<input v-model="fieldName" maxlength="128" @keydown.enter.prevent></label>
              <label class="field">JSON 字段值<input v-model="fieldValue" maxlength="8000" placeholder="文本、数字或 JSON" @keydown.enter.prevent="addJsonField"></label>
            </div>
            <div class="editor-actions">
              <button class="button primary" type="button" @click="addJsonField">加入请求体</button>
              <button class="button secondary" type="button" @click="addingField = false">取消</button>
            </div>
          </div>
          <template v-if="bodyMode === 'json' || bodyMode === 'raw'">
            <label v-if="bodyMode === 'raw'" class="field">内容类型<select v-model="contentType"><option>text/plain</option><option>application/xml</option><option>application/octet-stream</option></select></label>
            <label class="field">{{ bodyMode === 'json' ? 'JSON 请求体' : '原文请求体' }}<textarea v-model="body" rows="8" maxlength="12000" autocomplete="off" spellcheck="false"></textarea></label>
          </template>
          <template v-if="bodyMode === 'form' || bodyMode === 'multipart'">
            <div v-for="(item, index) in form" :key="index" class="pair">
              <input v-model="item.name" :aria-label="'表单字段名 ' + (index + 1)" maxlength="64" placeholder="字段">
              <input v-model="item.value" :aria-label="'表单字段值 ' + (index + 1)" maxlength="256" placeholder="值或变量引用">
              <button type="button" class="icon-button" :aria-label="'删除表单字段 ' + (index + 1)" @click="form.splice(index, 1)"><X :size="16" aria-hidden="true" /></button>
            </div>
            <div v-if="bodyMode === 'multipart'" class="editor-part">
              <div class="editor-fields">
                <label class="field">文件字段名<input v-model="uploadField" maxlength="64"></label>
                <label class="field">选择文件<input type="file" :disabled="uploads.length >= 2" @change="addUpload"></label>
              </div>
              <div v-for="(file, index) in uploads" :key="index" class="pair">
                <span>{{ file.name }} · {{ file.filename }}</span>
                <button type="button" class="button secondary" @click="uploads = uploads.filter((_, itemIndex) => itemIndex !== index)">移除文件</button>
              </div>
            </div>
          </template>
        </template>
      </section>
      <section v-else-if="section === 'assertions'" class="editor-part">
        <article v-for="(rule, index) in rules" :key="index" class="editor-grid-row">
          <label class="field">断言 {{ index + 1 }}<select v-model="rule.kind"><option value="status">HTTP 状态码</option><option value="json_field">JSON 字段</option><option value="duration">耗时上限（毫秒）</option><option value="text">响应包含文本</option></select></label>
          <label v-if="rule.kind === 'json_field'" class="field">字段路径<input v-model="rule.field" maxlength="128" placeholder="$.data.id"></label>
          <label v-if="['status', 'json_field'].includes(rule.kind)" class="field">比较方式<select v-model="rule.operator"><option value="eq">等于</option><option value="ne">不等于</option><option v-if="rule.kind === 'json_field'" value="lte">小于等于</option><option v-if="rule.kind === 'json_field'" value="contains">包含</option></select></label>
          <label class="field">预期值<input v-model="rule.expected" :aria-label="rule.kind === 'status' ? '预期状态码' : '预期值 ' + (index + 1)" maxlength="256"></label>
          <button type="button" class="button secondary" @click="rules.splice(index, 1)">移除断言</button>
        </article>
        <p v-if="!rules.length" class="editor-note">没有自定义断言时，HTTP 4xx、5xx 记为失败。</p>
        <button type="button" class="button secondary" :disabled="rules.length >= 16" @click="rules.push({ kind: 'status', field: '', expected: '200', operator: 'eq' })">添加断言</button>
      </section>
      <section v-else-if="section === 'extract'" class="editor-part">
        <article v-for="(rule, index) in extract" :key="index" class="editor-grid-row">
          <label class="field">变量名<input v-model="rule.name" maxlength="32" placeholder="order_id"></label>
          <label class="field">来源<select v-model="rule.source"><option value="json">JSON 字段</option><option value="header">响应头</option></select></label>
          <label class="field">字段或响应头<input v-model="rule.field" maxlength="128"></label>
          <label class="checkbox"><input v-model="rule.secret" type="checkbox"> 敏感值</label>
          <button type="button" class="button secondary" @click="extract.splice(index, 1)">移除提取</button>
        </article>
        <p class="editor-note" v-text="'提取结果会显示在响应区，同一场景的后续步骤可以用 {{变量名}} 引用。'"></p>
        <button type="button" class="button secondary" :disabled="extract.length >= 12" @click="extract.push({ name: '', source: 'json', field: '', secret: false })">添加提取规则</button>
      </section>
      <section v-else class="editor-part">
        <p class="editor-note">临时变量用于本次请求，优先于环境和工作区变量。凭证请存入环境。</p>
        <div v-for="(item, index) in temporary" :key="index" class="pair">
          <input v-model="item.name" :aria-label="'临时变量名 ' + (index + 1)" maxlength="32" placeholder="变量名">
          <input v-model="item.value" :aria-label="'临时变量值 ' + (index + 1)" maxlength="1024" placeholder="变量值">
          <button type="button" class="icon-button" :aria-label="'删除临时变量 ' + (index + 1)" @click="temporary.splice(index, 1)"><X :size="16" aria-hidden="true" /></button>
        </div>
        <button type="button" class="button secondary" :disabled="temporary.length >= 24" @click="temporary.push({ name: '', value: '' })">添加临时变量</button>
      </section>
    </fieldset>
  </form>
</template>

<style scoped>
.request-editor { padding: 16px; min-width: 0; }
fieldset { border: 0; padding: 0; margin: 0; min-width: 0; }
.request-top, .request-settings, .editor-fields, .pair, .editor-grid-row { display: grid; gap: 8px; align-items: end; }
.request-top { grid-template-columns: 92px minmax(0, 1fr); }
.request-actions { grid-column: 1 / -1; display: flex; justify-content: flex-end; flex-wrap: wrap; gap: 8px; }
.editor-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.paste-panel { display: grid; gap: 8px; padding: 10px; border: 1px solid var(--line); border-radius: 8px; }
.paste-choice { white-space: normal; overflow-wrap: anywhere; text-align: start; }
.request-settings { grid-template-columns: minmax(0, 1fr) minmax(100px, .6fr); margin-top: 11px; }
.editor-advanced { margin: 8px 0; font-size: 12px; color: var(--muted); }
.editor-fields { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.pair { grid-template-columns: repeat(2, minmax(0, 1fr)) auto; }
.editor-grid-row { grid-template-columns: repeat(auto-fit, minmax(102px, 1fr)); padding: 9px; border: 1px solid var(--line); border-radius: 8px; }
.editor-note { line-height: 1.55; margin: 6px 0; color: var(--muted); font-size: 12px; }
summary { cursor: pointer; }
details ul { padding-inline-start: 18px; }
.editor-tabs { display: flex; gap: 4px; flex-wrap: wrap; margin: 13px 0; padding-bottom: 7px; border-bottom: 1px solid var(--line); }
.editor-tabs button { background: transparent; color: var(--muted); padding: 6px 8px; border: 0; border-radius: 5px; }
.editor-tabs button[aria-pressed="true"] { background: var(--selected); color: var(--accent-text); font-weight: 650; }
.editor-part { display: grid; gap: 9px; }
.editor-part > .button { justify-self: start; }
input:not([type="checkbox"]), select, textarea { width: 100%; min-width: 0; min-height: 37px; color: var(--ink); background: var(--surface); border: 1px solid var(--line); padding: 6px 8px; border-radius: 7px; font: inherit; }
textarea { resize: vertical; font: 12px/1.65 Consolas, monospace; }
@media (max-width: 560px) { .request-top { grid-template-columns: 80px minmax(0, 1fr); } }
</style>
