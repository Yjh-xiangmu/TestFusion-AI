<script setup lang="ts">
import { computed, ref, shallowReactive, shallowRef, watch } from 'vue'
import { GitBranch, Sparkles } from '@lucide/vue'
import { RouterLink } from 'vue-router'
import StatusMessage from './shared/StatusMessage.vue'
import { ApiError, describeError, request } from './shared/session'
import {
  apiWrite, detectImportFormat, outcomeLabels, type ApiCase, type Assertion, type ImportDraft, type ImportFormat,
  type Library, type WorkspaceRequest,
} from './apiWorkspace'

type Entry = { id: number; draft: ImportDraft; title: string; expected: string; statusEdited: boolean; savedId?: number }
type Model = { id: number; name: string; model_id: string; provider: string; has_key: boolean }
type Analysis = { summary: string; notes: string[]; drafts: ImportDraft[] }
type Location = { collection_id: number | null; folder_id: number | null }
const props = defineProps<{
  mode: 'import' | 'ai'; library: Library; cases: ApiCase[]; source?: ImportDraft; sourceLocation: Location
}>()
const emit = defineEmits<{
  open: [item: ImportDraft]; openSaved: [item: ApiCase]; analyze: [item: ImportDraft]
  useCurrent: []; showRequest: []; saved: [items: ApiCase[]]; addToChain: [items: ApiCase[]]; refresh: []
}>()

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
const consent = ref(false)
const summary = ref('')
const notes = ref<string[]>([])
const generatedFor = ref('')
const busy = ref(false)
const generating = ref(false)
const error = ref('')
const notice = ref('')
const rows = computed(() => props.mode === 'import' ? imports.value : generations.value)
const selected = computed({
  get: () => props.mode === 'import' ? importSelection.value : aiSelection.value,
  set: (value: number[]) => {
    if (props.mode === 'import') importSelection.value = value
    else aiSelection.value = value
  },
})
const savedCases = computed(() => new Map(props.cases.map(item => [item.id, item])))
const unsaved = computed(() => rows.value.filter(item => item.savedId === undefined))
const folders = computed(() => props.library.folders.filter(item => item.collection_id === collectionId.value))
const formats = { browser: '浏览器请求 / HAR / fetch', curl: 'cURL', openapi: 'OpenAPI / Swagger JSON', postman: 'Postman 集合 JSON' }
const locations = { path: '路径', query: '查询参数', header: '请求头', body: 'JSON 请求体', form: '表单' }
const categories: Record<string, string> = {
  normal: '正常流程', required: '缺少必填', type: '数据类型', boundary: '边界值',
  auth: '鉴权行为', duplicate: '重复提交', business: '业务规则',
}
const presets = [
  { label: '正常与必填', goal: '优先覆盖正常请求和缺少必填字段的返回。' },
  { label: '类型与边界', goal: '优先检查字段类型和已知输入范围，标记待确认的预期。' },
  { label: '鉴权与重复提交', goal: '检查缺少鉴权时的业务返回，并说明重复提交用例需要如何编排。' },
]
let rowId = 0

watch(() => props.mode, mode => {
  error.value = ''
  notice.value = ''
  if (mode === 'ai') void loadModels()
}, { immediate: true })
watch(() => props.source, () => { consent.value = false })
watch(modelId, () => { consent.value = false })
watch(collectionId, () => {
  if (folderId.value !== null && !folders.value.some(item => item.id === folderId.value)) folderId.value = null
})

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

async function readFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  await operation(async () => {
    if (file.size > 256 * 1024) throw new Error('导入文件最多 256 KiB。')
    text.value = await file.text()
    format.value = file.name.toLowerCase().endsWith('.har') ? 'browser' : 'auto'
  })
}

function entries(drafts: ImportDraft[]) {
  return drafts.map(draft => {
    const status = draft.request.assertions.find(rule => rule.kind === 'status')
    return shallowReactive<Entry>({
      id: ++rowId, draft, title: draft.name, expected: status?.kind === 'status' ? String(status.expected) : '', statusEdited: false,
    })
  })
}

async function parse() {
  if (imports.value.some(item => item.savedId === undefined) && !window.confirm('替换当前的导入预览？')) return
  await operation(async () => {
    const kind = format.value === 'auto' ? detectImportFormat(text.value) : format.value
    const result = await apiWrite<{ drafts: ImportDraft[] }>('/import', 'POST', { format: kind, text: text.value })
    imports.value = entries(result.drafts)
    importSelection.value = []
    text.value = ''
    notice.value = '已解析 ' + result.drafts.length + ' 条请求。'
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
  if (generations.value.some(item => item.savedId === undefined) && !window.confirm('替换当前尚未入库的 AI 草稿？')) return
  await operation(async () => {
    generating.value = true
    let result: Analysis
    try {
      result = await apiWrite<Analysis>('/ai-drafts', 'POST', {
        request: base.request, evidence: base.analysis ?? { source: 'observed' }, share_metadata: true,
        model_config_id: model, objective: objective.value.trim(),
      }, 48_000)
    } finally {
      generating.value = false
    }
    generations.value = entries(result.drafts)
    aiSelection.value = []
    summary.value = result.summary
    notes.value = result.notes
    generatedFor.value = base.name
    collectionId.value = destination.collection_id
    folderId.value = destination.folder_id
    targetId.value = ''
    notice.value = '已生成 ' + result.drafts.length + ' 条草稿。'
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
  try {
    emit('open', prepared(entry))
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : '无法打开请求。'
  }
}

function analyze(entry: Entry) {
  error.value = ''
  try {
    emit('analyze', prepared(entry))
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : '无法打开请求。'
  }
}

function executionLabel(id: number) {
  const status = savedCases.value.get(id)?.last_status
  return status ? outcomeLabels[status] : '未执行'
}

function openSaved(id?: number) {
  if (id === undefined) return
  const item = savedCases.value.get(id)
  if (item) emit('openSaved', item)
}

function requestPreview(entry: Entry) {
  let config: WorkspaceRequest = entry.draft.request
  try { config = prepared(entry).request } catch { /* Keep the existing request visible while an edit is incomplete. */ }
  const mode = config.body_mode
  return JSON.stringify({
    query: config.query, headers: config.headers, auth: config.auth, cookies: config.cookies,
    body_mode: mode, body: mode === 'form' || mode === 'multipart' ? config.form_body : mode === 'raw' ? config.raw_body : config.json_body,
    assertions: config.assertions,
  }, null, 2)
}

async function adopt(addToChain = false) {
  const selection = props.mode === 'import' ? importSelection : aiSelection
  const picked = unsaved.value.filter(item => selection.value.includes(item.id)).slice(0, 24)
  if (!picked.length) return
  await operation(async () => {
    const cases = await apiWrite<ApiCase[]>('/cases/adopt', 'POST', { cases: picked.map(item => {
      const draft = prepared(item)
      return {
        name: draft.name, request: draft.request, analysis: draft.analysis ?? null,
        collection_id: collectionId.value, folder_id: folderId.value,
      }
    }) })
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
    notice.value = '已入库 ' + cases.length + ' 条用例。'
  })
}
</script>

<template>
  <div class="api-stack">
    <StatusMessage :message="error || notice" :tone="error ? 'error' : 'success'" />
    <form v-if="mode === 'import'" class="surface api-card" @submit.prevent="parse">
      <h2>导入请求和接口文档</h2>
      <div class="api-columns">
        <label class="field">输入格式<select v-model="format" :disabled="busy">
          <option value="auto">自动识别</option><option v-for="(label, value) in formats" :key="value" :value="value">{{ label }}</option>
        </select></label>
        <label class="field">选择文件<input type="file" accept=".json,.har,.txt,.curl" :disabled="busy" @change="readFile"></label>
      </div>
      <label class="field">粘贴请求或文档<textarea v-model="text" rows="6" maxlength="262144" required spellcheck="false" autocomplete="off" :disabled="busy"
        placeholder="例如浏览器 Network 请求、Copy as cURL，或 OpenAPI JSON"></textarea></label>
      <button class="button primary api-fit" type="submit" :disabled="busy || !text.trim()">解析并预览</button>
    </form>

    <div v-else class="api-ai-layout">
      <section class="surface api-card">
        <div class="api-section-heading"><h2>分析对象</h2><button class="button secondary" type="button" :disabled="busy" @click="emit('showRequest')">返回调试</button></div>
        <template v-if="source">
          <strong>{{ source.name }}</strong>
          <div class="api-case-line">
            <span class="api-method" :data-method="source.request.method">{{ source.request.method }}</span>
            <code class="api-ai-path">{{ source.request.path }}</code>
          </div>
        </template>
        <p v-else class="api-muted">请先打开一个要分析的接口请求。</p>
        <button class="button secondary api-fit" type="button" :disabled="busy" @click="emit('useCurrent')">使用当前请求</button>
      </section>

      <form class="surface api-card" @submit.prevent="generate">
        <div class="api-section-heading">
          <h2 class="api-heading-icon"><Sparkles :size="17" aria-hidden="true" /> AI 生成接口用例</h2>
          <RouterLink class="button secondary" to="/ai/models" target="_blank" rel="noopener" title="在新标签页打开模型配置">配置模型</RouterLink>
        </div>
        <StatusMessage :message="modelError" />
        <p v-if="!modelsLoading && !models.length && !modelError" class="api-muted">添加 OpenAI 或 DeepSeek 模型后即可生成草稿。</p>
        <div class="api-columns">
          <label class="field">使用模型<select v-model="modelId" required :disabled="busy || modelsLoading">
            <option :value="null" disabled>{{ modelsLoading ? '正在加载…' : '选择模型' }}</option>
            <option v-for="model in models" :key="model.id" :value="model.id">{{ model.name }} · {{ model.model_id }}</option>
          </select></label>
          <label class="field">测试重点<input v-model="objective" maxlength="100" :disabled="busy" placeholder="例如缺少订单 ID 时应返回什么"></label>
        </div>
        <div class="api-actions">
          <button v-for="preset in presets" :key="preset.label" class="button secondary" type="button" :disabled="busy" @click="objective = preset.goal">{{ preset.label }}</button>
          <button class="button secondary" type="button" :disabled="busy || modelsLoading" @click="loadModels">刷新模型</button>
        </div>
        <label class="api-inline-check"><input v-model="consent" type="checkbox" :disabled="busy"> 同意把字段结构、已知响应码和测试重点发送给所选模型</label>
        <button class="button primary api-fit" type="submit" :disabled="busy || !source || !modelId || !consent">{{ generating ? '正在生成…' : '生成用例草稿' }}</button>
      </form>
    </div>

    <section v-if="mode === 'ai' && summary" class="surface api-card">
      <div class="api-section-heading"><h2>分析结果</h2><p class="api-muted">{{ generatedFor }}</p></div>
      <p>{{ summary }}</p>
      <ul v-if="notes.length" class="api-ai-notes"><li v-for="(note, index) in notes" :key="index">{{ note }}</li></ul>
    </section>

    <section v-if="rows.length" class="surface api-card">
      <div class="api-section-heading"><h2>{{ mode === 'import' ? '导入预览' : '审核用例草稿' }}</h2><p class="api-muted">已选择 {{ selected.length }} 条</p></div>
      <div class="api-columns">
        <label class="field">入库集合<select v-model="collectionId" :disabled="busy">
          <option :value="null">未归类</option><option v-for="item in library.collections" :key="item.id" :value="item.id">{{ item.name }}</option>
        </select></label>
        <label class="field">入库目录<select v-model="folderId" :disabled="busy || collectionId === null">
          <option :value="null">集合根目录</option><option v-for="item in folders" :key="item.id" :value="item.id">{{ item.name }}</option>
        </select></label>
        <label class="field">未配置请求的目标<select v-model="targetId" :disabled="busy">
          <option value="">保留原地址</option><option v-for="item in library.targets" :key="item.id" :value="item.id">{{ item.name }}</option>
        </select></label>
      </div>
      <div class="api-actions">
        <button class="button secondary" type="button" :disabled="busy || !unsaved.length" @click="selected = unsaved.slice(0, 24).map(item => item.id)">全选待入库</button>
        <button class="button secondary" type="button" :disabled="busy || !selected.length" @click="selected = []">取消选择</button>
        <button class="button primary" type="button" :disabled="busy || !selected.length" @click="adopt()">确认入库</button>
        <button class="button secondary" type="button" :disabled="busy || !selected.length" @click="adopt(true)"><GitBranch :size="14" aria-hidden="true" /> 入库并加入链路</button>
      </div>
      <article v-for="item in rows" :key="item.id" class="api-row api-draft-card">
        <div class="api-section-heading">
          <label class="api-inline-check">
            <input v-model="selected" type="checkbox" :value="item.id" :disabled="busy || item.savedId !== undefined || (selected.length >= 24 && !selected.includes(item.id))">
            <span class="api-method" :data-method="item.draft.request.method">{{ item.draft.request.method }}</span>
            <strong>{{ item.title || item.draft.name }}</strong>
          </label>
          <span v-if="item.savedId !== undefined" class="api-state">已入库 · {{ executionLabel(item.savedId) }}</span>
          <span v-else-if="item.draft.category" class="api-muted">{{ categories[item.draft.category] }}</span>
        </div>
        <code class="api-ai-path">{{ item.draft.request.origin ?? '' }}{{ item.draft.request.path }}</code>
        <p v-if="item.draft.purpose">{{ item.draft.purpose }}</p>
        <ul v-if="item.draft.changes?.length || item.draft.omit_auth" class="api-ai-notes api-muted">
          <li v-for="(change, index) in item.draft.changes" :key="index">{{ change.action === 'omit' ? '移除' : '调整' }}{{ locations[change.location] }} {{ change.field }}</li>
          <li v-if="item.draft.omit_auth">清除鉴权，检查接口返回。</li>
        </ul>
        <div v-if="mode === 'ai' && item.savedId === undefined" class="api-columns">
          <label class="field">用例名称<input v-model="item.title" maxlength="80" :disabled="busy"></label>
          <label class="field">预期 HTTP 状态码<input v-model="item.expected" inputmode="numeric" maxlength="3" :disabled="busy" placeholder="待确认" @input="item.statusEdited = true"></label>
        </div>
        <p v-for="warning in item.draft.warnings" :key="warning" class="api-muted">{{ warning }}</p>
        <details>
          <summary>核对字段、请求和断言</summary>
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
          <button v-else class="button secondary" type="button" :disabled="busy || !savedCases.has(item.savedId)" @click="openSaved(item.savedId)">打开已入库用例</button>
          <button v-if="mode === 'import'" class="button secondary" type="button" :disabled="busy" @click="analyze(item)">用 AI 分析</button>
        </div>
      </article>
    </section>
  </div>
</template>
