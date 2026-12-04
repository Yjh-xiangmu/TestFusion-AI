<script setup lang="ts">
import { useApiConfirmation } from './apiConfirmation'
import { computed, ref, shallowReactive, shallowRef, watch } from 'vue'
import { FileText, GitBranch, Play, Sparkles } from '@lucide/vue'
import { RouterLink } from 'vue-router'
import StatusMessage from './shared/StatusMessage.vue'
import { ApiError, describeError, request } from './shared/session'
import {
  apiWrite, detectImportFormat, httpExecutionBrowserWait, outcomeLabels, requestTimeoutMs,
  type ApiCase, type Assertion, type DataRow, type ImportDraft,
  type ImportFormat, type Library, type RunRecord, type WorkspaceRequest,
} from './apiWorkspace'

type ObservedResponse = { status_code: number | null; body: string }
type Entry = {
  id: number; draft: ImportDraft; title: string; expected: string; statusEdited: boolean
  savedId?: number; lastRun?: RunRecord
}
type Model = { id: number; name: string; model_id: string; provider: string; has_key: boolean }
type Analysis = { summary: string; notes: string[]; drafts: ImportDraft[] }
type Location = { collection_id: number | null; folder_id: number | null }

const props = defineProps<{
  mode: 'import' | 'ai'; library: Library; cases: ApiCase[]; source?: ImportDraft; sourceLocation: Location
  observedResponse?: ObservedResponse | null; environmentId: number | null; sessionVariables?: DataRow
  review?: Analysis
}>()
const emit = defineEmits<{
  open: [item: ImportDraft]; openSaved: [item: ApiCase]; analyze: [item: ImportDraft]
  useCurrent: []; showRequest: []; saved: [items: ApiCase[]]; addToChain: [items: ApiCase[]]
  recordRun: [run: RunRecord]; refresh: []
  openAiCenter: []
}>()

const importEngine = ref<'ai' | 'rule'>('rule')
const confirm = useApiConfirmation()
const docMode = ref<'cases' | 'endpoints'>('cases')
const docBaseUrl = ref('')
const docObjective = ref('')
const docFilename = ref('')
const docBase64 = ref<string | null>(null)
const format = ref<ImportFormat | 'auto'>('auto')
const text = ref('')
const imports = shallowRef<Entry[]>([])
const generations = shallowRef<Entry[]>([])
const importSelection = ref<number[]>([])
const aiSelection = ref<number[]>([])
const targetId = ref('')
const collectionId = ref<number | null>(null)
const folderId = ref<number | null>(null)
const models = shallowRef<Model[]>([])
const modelId = ref<number | null>(null)
const modelError = ref('')
const modelsLoading = ref(false)
const objective = ref('')
const consent = ref(true)
const importSummary = ref('')
const importNotes = ref<string[]>([])
const importSourceLabel = ref('')
const aiSummary = ref('')
const aiNotes = ref<string[]>([])
const generatedFor = ref('')
const busy = ref(false)
const generating = ref(false)
const runningBatch = ref(false)
const error = ref('')
const notice = ref('')

const docPlaceholder = '直接粘贴任意格式的接口文档即可，例如：\n• 飞书 / 语雀 / Word 复制的接口说明和参数表格\n• Markdown 文档、YAML 或 Swagger/OpenAPI 片段\n• 自然语言描述（接口地址、请求方式、入参字段和返回说明）'
const rulePlaceholder = '粘贴浏览器 Network 请求、Copy as cURL、Postman JSON 或 OpenAPI JSON'

const rows = computed(() => props.mode === 'import' ? imports.value : generations.value)
const activeSummary = computed(() => props.mode === 'import' ? importSummary.value : aiSummary.value)
const activeNotes = computed(() => props.mode === 'import' ? importNotes.value : aiNotes.value)
const activeSourceLabel = computed(() => props.mode === 'import' ? importSourceLabel.value : generatedFor.value)
const selected = computed({
  get: () => props.mode === 'import' ? importSelection.value : aiSelection.value,
  set: (value: number[]) => {
    if (props.mode === 'import') importSelection.value = value
    else aiSelection.value = value
  },
})
const savedCases = computed(() => new Map(props.cases.map(item => [item.id, item])))
const unsaved = computed(() => rows.value.filter(item => item.savedId === undefined))
const savedRows = computed(() => rows.value.filter(item => item.savedId !== undefined))
const folders = computed(() => props.library.folders.filter(item => item.collection_id === collectionId.value))
const formats = { browser: '浏览器请求 / HAR / fetch', curl: 'cURL', openapi: 'OpenAPI / Swagger JSON', postman: 'Postman JSON' }
const locations = { path: '路径', query: '查询参数', header: '请求头', body: 'JSON 请求体', form: '表单' }
const categories: Record<string, string> = {
  normal: '正常流程', required: '缺少必填', type: '数据类型', boundary: '边界值',
  auth: '鉴权行为', duplicate: '重复提交', business: '业务规则', malformed: '畸形 JSON',
}
const presets = [
  { label: '全面回归用例', goal: '覆盖正常流程、关键必填缺失、字段类型错误、边界值与鉴权校验，并结合响应生成字段断言。' },
  { label: '登录与鉴权', goal: '重点覆盖正确凭证、错误密码、空账号/空密码、缺少鉴权头，并为正向登录提取 token。' },
  { label: '边界与异常', goal: '重点检查空字符串、超长文本、负数、非法格式和异常状态码断言。' },
]
let rowId = 0

watch([() => props.mode, importEngine], ([mode, engine]) => {
  error.value = ''
  notice.value = ''
  if (!props.review && (mode === 'ai' || engine === 'ai')) void loadModels()
}, { immediate: true })
watch(collectionId, () => {
  if (folderId.value !== null && !folders.value.some(item => item.id === folderId.value)) folderId.value = null
})
watch(() => props.review, result => {
  if (!result) return
  generations.value = entries(result.drafts)
  aiSelection.value = generations.value.map(item => item.id)
  aiSummary.value = result.summary
  aiNotes.value = result.notes
  generatedFor.value = '已确认的测试点'
  collectionId.value = props.sourceLocation.collection_id
  folderId.value = props.sourceLocation.folder_id
  error.value = ''
  notice.value = ''
}, { immediate: true })

async function operation(callback: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    await callback()
  } catch (failure) {
    error.value = failure instanceof ApiError ? describeError(failure) : failure instanceof Error ? failure.message : '操作失败。'
  } finally {
    busy.value = false
  }
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = ''
  const chunk = 0x8000
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk))
  }
  return btoa(binary)
}

async function readFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  await operation(async () => {
    const lower = file.name.toLowerCase()
    if (lower.endsWith('.docx')) {
      if (file.size > 1536 * 1024) throw new Error('Word (.docx) 文档不能超过 1.5 MB。')
      docBase64.value = bytesToBase64(new Uint8Array(await file.arrayBuffer()))
      docFilename.value = file.name
      text.value = ''
      importEngine.value = 'ai'
      notice.value = `已载入 Word 文档「${file.name}」，点击下方按钮即可交给 AI 分析。`
      return
    }
    if (file.size > 256 * 1024) throw new Error('文本类接口文档最多 256 KiB。')
    docBase64.value = null
    docFilename.value = file.name
    text.value = await file.text()
    format.value = lower.endsWith('.har') ? 'browser' : 'auto'
    notice.value = `已读取文件「${file.name}」。`
  })
}

function clearDocFile() {
  docBase64.value = null
  docFilename.value = ''
}

function entries(drafts: ImportDraft[]) {
  return drafts.map(draft => {
    const status = draft.request.assertions.find(rule => rule.kind === 'status')
    return shallowReactive<Entry>({
      id: ++rowId, draft, title: draft.name, expected: status?.kind === 'status' ? String(status.expected) : '', statusEdited: false,
    })
  })
}

function formatAssertion(rule: Assertion): string {
  if (rule.kind === 'status') return `状态码 ${rule.operator === 'ne' ? '≠' : '='} ${rule.expected}`
  if (rule.kind === 'duration') return `耗时 ≤ ${rule.expected}ms`
  if (rule.kind === 'text') return `包含 "${rule.expected}"`
  const op = { eq: '=', ne: '≠', lte: '≤', contains: '包含' }[rule.operator ?? 'eq']
  return `${rule.field} ${op} ${JSON.stringify(rule.expected)}`
}

function passSummary(run: RunRecord): string {
  const list = run.steps[0]?.result.assertions ?? []
  if (!list.length) return ''
  const passed = list.filter(item => item.passed).length
  return `断言 ${passed}/${list.length}`
}

async function parseByRule() {
  if (imports.value.some(item => item.savedId === undefined) && !await confirm('替换当前的导入预览？')) return
  await operation(async () => {
    const kind = format.value === 'auto' ? detectImportFormat(text.value) : format.value
    const result = await apiWrite<{ drafts: ImportDraft[] }>('/import', 'POST', { format: kind, text: text.value })
    imports.value = entries(result.drafts)
    importSelection.value = imports.value.slice(0, 24).map(item => item.id)
    importSummary.value = ''
    importNotes.value = []
    importSourceLabel.value = ''
    text.value = ''
    notice.value = '已解析 ' + result.drafts.length + ' 条请求，默认全选可直接入库。'
  })
}

async function analyzeDocByAi() {
  const model = modelId.value
  if (!model || !consent.value) return
  if (!docBase64.value && !text.value.trim()) return
  if (imports.value.some(item => item.savedId === undefined) && !await confirm('替换当前尚未入库的文档分析草稿？')) return
  await operation(async () => {
    generating.value = true
    let result: Analysis
    try {
      result = await apiWrite<Analysis>('/ai-parse-doc', 'POST', {
        model_config_id: model,
        text: docBase64.value ? '' : text.value,
        docx_base64: docBase64.value,
        filename: docFilename.value,
        base_url: docBaseUrl.value.trim(),
        mode: docMode.value,
        objective: docObjective.value.trim(),
        share_metadata: true,
      }, 250_000)
    } finally {
      generating.value = false
    }
    imports.value = entries(result.drafts)
    importSelection.value = imports.value.slice(0, 24).map(item => item.id)
    importSummary.value = result.summary
    importNotes.value = result.notes
    importSourceLabel.value = docFilename.value || '粘贴的接口文档'
    notice.value = `AI 已从文档识别并生成 ${result.drafts.length} 条用例，默认全选，可直接点「入库并立即运行」。`
  })
}

async function loadModels() {
  if (modelsLoading.value) return
  modelsLoading.value = true
  modelError.value = ''
  try {
    models.value = (await request<Model[]>('/ai/model-configs')).filter(model => model.has_key)
    if (!models.value.some(model => model.id === modelId.value)) modelId.value = models.value[0]?.id ?? null
  } catch (failure) {
    modelError.value = describeError(failure)
  } finally {
    modelsLoading.value = false
  }
}

async function generate() {
  const model = modelId.value
  const base = props.source
  const destination = props.sourceLocation
  if (!model || !base || !consent.value) return
  if (generations.value.some(item => item.savedId === undefined) && !await confirm('替换当前尚未入库的 AI 草稿？')) return
  await operation(async () => {
    generating.value = true
    let result: Analysis
    try {
      result = await apiWrite<Analysis>('/ai-drafts', 'POST', {
        request: base.request,
        evidence: base.analysis ?? { source: 'observed' },
        observed_response: props.observedResponse ?? null,
        share_metadata: true,
        model_config_id: model,
        objective: objective.value.trim(),
      }, 190_000)
    } finally {
      generating.value = false
    }
    generations.value = entries(result.drafts)
    aiSelection.value = generations.value.slice(0, 24).map(item => item.id)
    aiSummary.value = result.summary
    aiNotes.value = result.notes
    generatedFor.value = base.name
    collectionId.value = destination.collection_id
    folderId.value = destination.folder_id
    targetId.value = ''
    notice.value = '已生成 ' + result.drafts.length + ' 条测试用例并默认全选，可直接点击「入库并立即运行」。'
  })
}

function prepared(entry: Entry): ImportDraft {
  const draft = entry.draft
  const title = entry.title.trim()
  if (!title) throw new Error('请填写用例名称。')
  const target = props.library.targets.find(item => item.id === targetId.value)
  let config = draft.request
  if (target && config.target_id === 'unconfigured') {
    config = { ...config, target_id: target.id, origin: config.origin ? target.origin : null }
  }
  if (entry.statusEdited) {
    const expected = entry.expected.trim()
    if (expected && !/^[1-5][0-9]{2}$/.test(expected)) throw new Error('「' + title + '」的预期状态码需为 100–599。')
    const assertions: Assertion[] = config.assertions.filter(rule => rule.kind !== 'status')
    if (expected) assertions.unshift({ kind: 'status', expected: Number(expected) })
    config = { ...config, assertions }
  }
  return { ...draft, name: title, request: config }
}

function openEditor(entry: Entry) {
  error.value = ''
  try { emit('open', prepared(entry)) }
  catch (failure) { error.value = failure instanceof Error ? failure.message : '无法打开请求。' }
}

function analyze(entry: Entry) {
  error.value = ''
  try { emit('analyze', prepared(entry)) }
  catch (failure) { error.value = failure instanceof Error ? failure.message : '无法打开请求。' }
}

function executionLabel(entry: Entry) {
  const status = entry.lastRun?.status ?? (entry.savedId !== undefined ? savedCases.value.get(entry.savedId)?.last_status : null)
  return status ? outcomeLabels[status] : '未执行'
}

function openSaved(id?: number) {
  if (id === undefined) return
  const item = savedCases.value.get(id)
  if (item) emit('openSaved', item)
}

function requestPreview(entry: Entry) {
  let config: WorkspaceRequest = entry.draft.request
  try { config = prepared(entry).request } catch { /* 保持展示已有请求 */ }
  const mode = config.body_mode
  return JSON.stringify({
    query: config.query, headers: config.headers, auth: config.auth, cookies: config.cookies,
    body_mode: mode, body: mode === 'form' || mode === 'multipart' ? config.form_body : mode === 'raw' ? config.raw_body : config.json_body,
    assertions: config.assertions, extract: config.extract ?? [],
  }, null, 2)
}

async function adoptInternal(addToChain = false): Promise<Entry[]> {
  const selection = props.mode === 'import' ? importSelection : aiSelection
  const picked = unsaved.value.filter(item => selection.value.includes(item.id)).slice(0, 24)
  if (!picked.length) return []
  const cases = await apiWrite<ApiCase[]>('/cases/adopt', 'POST', {
    cases: picked.map(item => {
      const draft = prepared(item)
      return {
        name: draft.name, request: draft.request, analysis: draft.analysis ?? null,
        collection_id: collectionId.value, folder_id: folderId.value,
      }
    }),
  })
  picked.forEach((item, index) => {
    const saved = cases[index]
    if (saved) {
      item.savedId = saved.id
      item.title = saved.name
      item.draft = { ...item.draft, request: saved.request }
    }
  })
  selection.value = []
  emit('saved', cases)
  if (addToChain) emit('addToChain', cases)
  emit('refresh')
  return picked
}

async function runEntries(targets: Entry[]) {
  if (!targets.length) return
  runningBatch.value = true
  let passed = 0
  let failed = 0
  try {
    for (const item of targets) {
      if (item.savedId === undefined) continue
      const run = await apiWrite<RunRecord>('/cases/' + item.savedId + '/run', 'POST', {
        environment_id: props.environmentId,
        variables: props.sessionVariables ?? {},
      }, httpExecutionBrowserWait(requestTimeoutMs.maximum))
      item.lastRun = run
      emit('recordRun', run)
      if (run.status === 'passed' || run.status === 'completed') passed += 1
      else failed += 1
    }
    emit('refresh')
    notice.value = `自动化执行完成：共 ${targets.length} 条，通过 ${passed} 条，失败/异常 ${failed} 条。`
  } finally {
    runningBatch.value = false
  }
}

async function adopt(addToChain = false) {
  await operation(async () => {
    const picked = await adoptInternal(addToChain)
    if (picked.length) notice.value = '已入库 ' + picked.length + ' 条用例。'
  })
}

async function adoptAndRun() {
  await operation(async () => {
    const adopted = selected.value.length ? await adoptInternal(false) : []
    const targets = adopted.length ? adopted : savedRows.value
    if (!targets.length) throw new Error('请先勾选要入库执行的用例。')
    await runEntries(targets)
  })
}

async function runSingle(entry: Entry) {
  if (entry.savedId === undefined) return
  await operation(async () => { await runEntries([entry]) })
}
</script>

<template>
  <div class="api-stack">
    <StatusMessage :message="error || notice" :tone="error ? 'error' : 'success'" />

    <section v-if="mode === 'import' && !review" class="surface api-card">
      <div class="api-section-heading">
        <div class="segmented">
          <button type="button" :class="{ active: importEngine === 'ai' }" @click="emit('openAiCenter')">
            AI 智能分析文档（任意格式）
          </button>
          <button type="button" :class="{ active: importEngine === 'rule' }" @click="importEngine = 'rule'">
            规则快速解析（cURL / Postman / OpenAPI JSON）
          </button>
        </div>
        <RouterLink v-if="importEngine === 'ai'" class="api-btn secondary xs" to="/ai/models" target="_blank" rel="noopener">
          配置 AI 模型
        </RouterLink>
      </div>

      <form v-if="importEngine === 'ai'" class="api-stack" @submit.prevent="analyzeDocByAi">
        <StatusMessage :message="modelError" />
        <p v-if="!modelsLoading && !models.length && !modelError" class="api-muted">
          还没有可用的 AI 模型，请先点击右上角「配置 AI 模型」添加 DeepSeek 或 OpenAI 密钥。
        </p>

        <div class="api-columns">
          <label class="field">使用模型
            <select v-model="modelId" required :disabled="busy || modelsLoading">
              <option :value="null" disabled>{{ modelsLoading ? '正在加载…' : '选择模型' }}</option>
              <option v-for="model in models" :key="model.id" :value="model.id">{{ model.name }} · {{ model.model_id }}</option>
            </select>
          </label>
          <label class="field">分析方式
            <select v-model="docMode" :disabled="busy">
              <option value="cases">识别接口并生成多维度测试用例</option>
              <option value="endpoints">仅提取接口列表（每接口 1 条正向用例）</option>
            </select>
          </label>
          <label class="field">服务基础地址（可选，便于直接运行）
            <input v-model="docBaseUrl" maxlength="240" :disabled="busy" placeholder="例如 http://124.221.181.23:8090" />
          </label>
        </div>

        <div class="api-columns">
          <label class="field">上传文档（支持 Word .docx / Markdown / YAML / JSON / TXT）
            <input type="file" accept=".docx,.md,.markdown,.txt,.yaml,.yml,.json,.har,.curl" :disabled="busy" @change="readFile" />
          </label>
          <label class="field">测试重点（选填）
            <input v-model="docObjective" maxlength="200" :disabled="busy" placeholder="例如：重点覆盖必填缺失、登录鉴权和金额边界" />
          </label>
        </div>

        <div v-if="docBase64" class="info-box indigo" style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <span style="display:inline-flex;align-items:center;gap:6px;">
            <FileText :size="15" aria-hidden="true" /> 已载入 Word 文档：<strong>{{ docFilename }}</strong>（将自动提取正文与参数表格交给 AI 分析）
          </span>
          <button type="button" class="api-btn secondary xs" :disabled="busy" @click="clearDocFile">移除文件</button>
        </div>

        <label v-else class="field">粘贴接口文档内容（不限格式）
          <textarea v-model="text" rows="8" maxlength="262144" spellcheck="false" autocomplete="off" :disabled="busy"
            :placeholder="docPlaceholder"></textarea>
        </label>

        <div class="api-actions">
          <button class="api-btn primary" type="submit" :disabled="busy || !modelId || !consent || (!docBase64 && !text.trim())">
            <Sparkles :size="14" aria-hidden="true" /> {{ generating ? 'AI 正在阅读文档并设计用例…' : 'AI 分析文档并生成用例' }}
          </button>
          <button class="api-btn secondary" type="button" :disabled="busy || modelsLoading" @click="loadModels">刷新模型</button>
        </div>
      </form>

      <form v-else class="api-stack" @submit.prevent="parseByRule">
        <div class="api-columns">
          <label class="field">输入格式
            <select v-model="format" :disabled="busy">
              <option value="auto">自动识别</option>
              <option v-for="(label, value) in formats" :key="value" :value="value">{{ label }}</option>
            </select>
          </label>
          <label class="field">选择文件
            <input type="file" accept=".json,.har,.txt,.curl" :disabled="busy" @change="readFile" />
          </label>
        </div>
        <label class="field">粘贴请求或标准 JSON 文档
          <textarea v-model="text" rows="6" maxlength="262144" required spellcheck="false" autocomplete="off" :disabled="busy"
            :placeholder="rulePlaceholder"></textarea>
        </label>
        <button class="api-btn primary api-fit" type="submit" :disabled="busy || !text.trim()">解析并预览</button>
      </form>
    </section>

    <div v-else-if="!review" class="api-ai-layout">
      <section class="surface api-card">
        <div class="api-section-heading"><h2>分析对象</h2><button class="button secondary" type="button" :disabled="busy" @click="emit('showRequest')">返回调试</button></div>
        <template v-if="source">
          <strong>{{ source.name }}</strong>
          <div class="api-case-line">
            <span class="api-method" :data-method="source.request.method">{{ source.request.method }}</span>
            <code class="api-ai-path">{{ source.request.origin ?? '' }}{{ source.request.path }}</code>
          </div>
          <p v-if="observedResponse" class="api-muted">
            <span class="api-badge" data-tone="teal">已附带实测响应 · HTTP {{ observedResponse.status_code ?? '—' }}</span>
            AI 将结合返回字段生成精准断言与提取规则。
          </p>
          <p v-else class="api-muted">提示：先在「请求调试」发送一次请求后再点 AI 设计，生成的 JSON 字段断言会更准确。</p>
        </template>
        <p v-else class="api-muted">请先打开一个要分析的接口请求。</p>
        <button class="button secondary api-fit" type="button" :disabled="busy" @click="emit('useCurrent')">同步当前请求</button>
      </section>

      <form class="surface api-card" @submit.prevent="generate">
        <div class="api-section-heading">
          <h2 class="api-heading-icon"><Sparkles :size="17" aria-hidden="true" /> AI 设计接口自动化用例</h2>
          <RouterLink class="button secondary" to="/ai/models" target="_blank" rel="noopener" title="在新标签页打开模型配置">配置模型</RouterLink>
        </div>
        <StatusMessage :message="modelError" />
        <p v-if="!modelsLoading && !models.length && !modelError" class="api-muted">先在「AI 模型配置」添加 OpenAI 或 DeepSeek 密钥即可使用。</p>
        <div class="api-columns">
          <label class="field">使用模型<select v-model="modelId" required :disabled="busy || modelsLoading">
            <option :value="null" disabled>{{ modelsLoading ? '正在加载…' : '选择模型' }}</option>
            <option v-for="model in models" :key="model.id" :value="model.id">{{ model.name }} · {{ model.model_id }}</option>
          </select></label>
          <label class="field">测试重点（选填）<input v-model="objective" maxlength="200" :disabled="busy" placeholder="例如覆盖密码错误、空参数、鉴权缺失"></label>
        </div>
        <div class="api-actions">
          <button v-for="preset in presets" :key="preset.label" class="button secondary" type="button" :disabled="busy" @click="objective = preset.goal">{{ preset.label }}</button>
          <button class="button secondary" type="button" :disabled="busy || modelsLoading" @click="loadModels">刷新模型</button>
        </div>
        <label class="api-inline-check"><input v-model="consent" type="checkbox" :disabled="busy"> 允许将接口路径、脱敏参数结构与响应样本发送给所选模型</label>
        <button class="button primary api-fit" type="submit" :disabled="busy || !source || !modelId || !consent">{{ generating ? 'AI 正在分析并设计用例…' : '生成自动化用例草稿' }}</button>
      </form>
    </div>

    <section v-if="activeSummary" class="surface api-card">
      <div class="api-section-heading"><h2>AI 分析结论</h2><p class="api-muted">{{ activeSourceLabel }}</p></div>
      <p>{{ activeSummary }}</p>
      <ul v-if="activeNotes.length" class="api-ai-notes"><li v-for="(note, index) in activeNotes" :key="index">{{ note }}</li></ul>
    </section>

    <section v-if="rows.length" class="surface api-card">
      <div class="api-section-heading">
        <h2>用例草稿与自动化执行</h2>
        <p class="api-muted">共 {{ rows.length }} 条 · 已勾选 {{ selected.length }} 条待入库</p>
      </div>
      <div class="api-columns">
        <label class="field">入库项目<select v-model="collectionId" :disabled="busy">
          <option :value="null">未归类</option><option v-for="item in library.collections" :key="item.id" :value="item.id">{{ item.name }}</option>
        </select></label>
        <label class="field">入库模块<select v-model="folderId" :disabled="busy || collectionId === null">
          <option :value="null">项目下</option><option v-for="item in folders" :key="item.id" :value="item.id">{{ item.name }}</option>
        </select></label>
        <label v-if="library.targets.length" class="field">绑定授权目标（可选）<select v-model="targetId" :disabled="busy">
          <option value="">直接保留原 URL</option><option v-for="item in library.targets" :key="item.id" :value="item.id">{{ item.name }}</option>
        </select></label>
      </div>
      <div class="api-actions">
        <button class="button secondary" type="button" :disabled="busy || !unsaved.length" @click="selected = unsaved.slice(0, 24).map(item => item.id)">全选待入库</button>
        <button class="button secondary" type="button" :disabled="busy || !selected.length" @click="selected = []">取消选择</button>
        <button class="button primary" type="button" :disabled="busy || (!selected.length && !savedRows.length)" @click="adoptAndRun">
          <Play :size="14" aria-hidden="true" /> {{ runningBatch ? '正在逐条执行…' : selected.length ? '入库并立即运行' : '全部重新运行' }}
        </button>
        <button class="button secondary" type="button" :disabled="busy || !selected.length" @click="adopt()">仅确认入库</button>
        <button class="button secondary" type="button" :disabled="busy || !selected.length" @click="adopt(true)"><GitBranch :size="14" aria-hidden="true" /> 入库并加入流程</button>
      </div>
      <article v-for="item in rows" :key="item.id" class="api-row api-draft-card">
        <div class="api-section-heading">
          <label class="api-inline-check">
            <input v-model="selected" type="checkbox" :value="item.id" :disabled="busy || item.savedId !== undefined || (selected.length >= 24 && !selected.includes(item.id))">
            <span class="api-method" :data-method="item.draft.request.method">{{ item.draft.request.method }}</span>
            <strong>{{ item.title || item.draft.name }}</strong>
          </label>
          <div class="api-draft-tags">
            <span v-if="item.draft.category" class="api-badge">{{ categories[item.draft.category] ?? item.draft.category }}</span>
            <span v-if="item.savedId !== undefined" class="api-state" :data-state="item.lastRun?.status ?? 'queued'">已入库 · {{ executionLabel(item) }}</span>
          </div>
        </div>
        <code class="api-ai-path">{{ item.draft.request.origin ?? '' }}{{ item.draft.request.path }}</code>
        <p v-if="item.draft.purpose">{{ item.draft.purpose }}</p>
        <div v-if="item.draft.request.assertions.length || item.draft.request.extract?.length" class="api-draft-tags">
          <span v-for="(rule, index) in item.draft.request.assertions" :key="'a' + index" class="api-badge" data-tone="teal">{{ formatAssertion(rule) }}</span>
          <span v-for="(ext, index) in item.draft.request.extract ?? []" :key="'e' + index" class="api-badge" data-tone="amber">提取 {{ ext.name }} ← {{ ext.field }}</span>
        </div>
        <ul v-if="item.draft.changes?.length || item.draft.omit_auth" class="api-ai-notes api-muted">
          <li v-for="(change, index) in item.draft.changes" :key="index">{{ change.action === 'omit' ? '移除' : '调整' }} {{ locations[change.location] }} <code>{{ change.field }}</code></li>
          <li v-if="item.draft.omit_auth">清除鉴权信息，验证未授权响应。</li>
        </ul>
        <div v-if="item.lastRun" class="api-draft-result">
          <span class="api-state" :data-state="item.lastRun.status">{{ outcomeLabels[item.lastRun.status] }}</span>
          <span>HTTP {{ item.lastRun.steps[0]?.result.status_code ?? '—' }}</span>
          <span>{{ item.lastRun.steps[0]?.result.duration_ms ?? 0 }} ms</span>
          <span v-if="passSummary(item.lastRun)">{{ passSummary(item.lastRun) }}</span>
          <span v-if="item.lastRun.steps[0]?.result.error" class="api-danger">{{ item.lastRun.steps[0]?.result.error }}</span>
        </div>
        <div v-if="item.savedId === undefined" class="api-columns">
          <label class="field">用例名称<input v-model="item.title" maxlength="80" :disabled="busy"></label>
          <label class="field">预期 HTTP 状态码<input v-model="item.expected" inputmode="numeric" maxlength="3" :disabled="busy" placeholder="例如 200 或 400" @input="item.statusEdited = true"></label>
        </div>
        <p v-for="warning in item.draft.warnings" :key="warning" class="api-muted">{{ warning }}</p>
        <details>
          <summary>查看完整请求体与断言配置</summary>
          <div class="api-stack api-scroll">
            <p v-if="item.draft.analysis?.status_codes.length" class="api-muted">已知响应码 {{ item.draft.analysis.status_codes.join('、') }}</p>
            <table v-if="item.draft.analysis?.fields?.length" class="api-table">
              <thead><tr><th>字段</th><th>位置</th><th>类型</th><th>必填</th></tr></thead>
              <tbody><tr v-for="(field, index) in item.draft.analysis.fields" :key="index">
                <td>{{ field.name }}</td><td>{{ locations[field.location] }}</td><td>{{ field.kind }}</td><td>{{ field.required === null ? '待确认' : field.required ? '是' : '可选' }}</td>
              </tr></tbody>
            </table>
            <pre class="api-draft-json">{{ requestPreview(item) }}</pre>
          </div>
        </details>
        <div class="api-actions">
          <button v-if="item.savedId === undefined" class="button secondary" type="button" :disabled="busy" @click="openEditor(item)">在调试器中编辑</button>
          <template v-else>
            <button class="button secondary" type="button" :disabled="busy" @click="runSingle(item)"><Play :size="13" aria-hidden="true" /> 单独运行</button>
            <button class="button secondary" type="button" :disabled="busy || !savedCases.has(item.savedId)" @click="openSaved(item.savedId)">在调试器打开</button>
          </template>
          <button v-if="mode === 'import'" class="button secondary" type="button" :disabled="busy" @click="analyze(item)">继续 AI 细化</button>
        </div>
      </article>
    </section>
  </div>
</template>
