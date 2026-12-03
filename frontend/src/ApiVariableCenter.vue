<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import StatusMessage from './shared/StatusMessage.vue'
import { useApiConfirmation } from './apiConfirmation'
import { ApiError, describeError, request } from './shared/session'
import {
  apiRead, apiWrite, datasetModes, datasetsFor, parseScalarInput, readHeaderPool, readPool, scopeLabels,
  type ApiCase, type DataRow, type Dataset, type DatasetReadMode, type HeaderPool, type JsonScalar, type Library,
  type LiveExtraction, type Pool, type PoolHeader, type PoolVariable, type Scenario, type Scope, type VariableRule,
} from './apiWorkspace'

type Tab = 'fixed' | 'headers' | 'random' | 'ai' | 'python' | 'csv' | 'session'
type Model = { id: number; name: string; model_id: string; has_key: boolean }
type Definition = Pick<PoolVariable, 'name' | 'source_type' | 'description' | 'value' | 'rule' | 'script' | 'secret'>
type Suggestion = { definition: Definition; samples: JsonScalar[] }

const props = defineProps<{
  initial: Scope; initialTab?: Tab; library: Library; cases: ApiCase[]; scenarios: Scenario[]
  activeCase?: number; live: LiveExtraction[]; overrides: DataRow
}>()
const emit = defineEmits<{
  close: []; changed: []; clearOverrides: []; setOverride: [name: string, value: JsonScalar]
  removeOverride: [name: string]; locate: [item: LiveExtraction]
}>()

const tabs: { id: Tab; label: string }[] = [
  { id: 'fixed', label: '固定变量' },
  { id: 'headers', label: '公共请求头' },
  { id: 'random', label: 'JMeter 随机' },
  { id: 'ai', label: '✨ AI 生成规则' },
  { id: 'python', label: 'Python 脚本' },
  { id: 'csv', label: 'CSV 参数化' },
  { id: 'session', label: '提取与临时' },
]
const sourceLabels = { fixed: '固定', random: '随机', python: 'Python', ai: 'AI规则' }
const rules: Record<VariableRule['kind'], string> = {
  mobile_cn: '中国大陆随机手机号 (11位)',
  mobile_tw: '台湾格式测试手机号 (09xxxxxxxx)',
  name_zh: '随机中文姓名',
  email: '随机测试邮箱',
  integer: '指定范围随机整数',
  uuid: '随机 UUID v4',
  timestamp: '当前毫秒时间戳',
}
const scripts = [
  { label: '随机手机号段', code: 'result = "0911" + str(random.randint(100000, 999999))' },
  { label: '时间戳 MD5', code: 'result = hashlib.md5(str(int(time.time() * 1000))).hexdigest()' },
  { label: 'SHA256 加签', code: 'result = hashlib.sha256(str(vars.get("payload", ""))).hexdigest()' },
  { label: '订单流水号', code: 'result = "TF-" + str(int(time.time() * 1000)) + "-" + str(random.randint(1000, 9999))' },
]

const encodeScope = (item: Scope) => item.scope_type + ':' + (item.scope_id ?? '')
const confirm = useApiConfirmation()
const selectedScope = ref(encodeScope(props.initial))
const tab = ref<Tab>(props.initialTab ?? 'fixed')
const inherited = ref(true)
const category = ref('全部')
const selectedCategory = ref('默认分类')
const newCategory = ref('')
const addingCategory = ref(false)
const pool = shallowRef<Pool>({ items: [], effective: [], categories: ['默认分类'] })
const headerPool = shallowRef<HeaderPool>({ items: [], effective: [] })
const error = ref('')
const notice = ref('')
const busy = ref(false)
const loading = ref(false)
let loadVersion = 0
let modelsLoaded = false

const editable = ref<number | null>(null)
const name = ref('')
const value = ref('')
const description = ref('')
const secret = ref(false)
const ruleKind = ref<VariableRule['kind']>('mobile_tw')
const min = ref(1000)
const max = ref(9999)
const script = ref(scripts[0].code)
const samples = shallowRef<JsonScalar[]>([])
const previewInputs = ref('{}')
const models = shallowRef<Model[]>([])
const modelId = ref<number | null>(null)
const prompt = ref('')
const consent = ref(true)
const suggestions = shallowRef<Suggestion[]>([])
const chosen = ref<number[]>([])
const overrideName = ref('')
const overrideValue = ref('')

const editableHeader = ref<number | null>(null)
const headerName = ref('')
const headerValue = ref('')
const headerEnabled = ref(true)
const headerDescription = ref('')

const csvId = ref<number>()
const csvName = ref('')
const delimiter = ref(',')
const hasHeader = ref(true)
const readMode = ref<DatasetReadMode>('sequential')
const columns = ref<string[]>(['phone', 'nickname'])
const cells = ref<string[][]>([['', '']])

const scopes = computed<{ scope: Scope; label: string }[]>(() => {
  const active = props.cases.find(item => item.id === (props.initial.scope_type === 'api' ? props.initial.scope_id : props.activeCase))
  return [
    { scope: { scope_type: 'global', scope_id: null }, label: '🌐 全局变量池（所有项目通用）' },
    ...props.library.collections.map(item => ({
      scope: { scope_type: 'project' as const, scope_id: item.id },
      label: '📦 项目 · ' + item.name,
    })),
    ...props.library.folders.map(item => ({
      scope: { scope_type: 'module' as const, scope_id: item.id },
      label: '📁 模块 · ' + (props.library.collections.find(project => project.id === item.collection_id)?.name ?? '') + ' / ' + item.name,
    })),
    ...(active ? [{ scope: { scope_type: 'api' as const, scope_id: active.id }, label: '🔹 当前单接口 · ' + active.name }] : []),
  ]
})
const scope = computed<Scope>(() => scopes.value.find(item => encodeScope(item.scope) === selectedScope.value)?.scope ?? props.initial)
const scopeName = computed(() => scopes.value.find(item => encodeScope(item.scope) === selectedScope.value)?.label ?? scopeLabels[scope.value.scope_type])
const items = computed(() => pool.value.items.filter(item => category.value === '全部' || item.category === category.value))
const csvList = computed(() => {
  const selected = scope.value
  const folder = props.library.folders.find(item => selected.scope_type === 'module' && item.id === selected.scope_id)
  const api = props.cases.find(item => selected.scope_type === 'api' && item.id === selected.scope_id)
  const project = folder?.collection_id ?? api?.collection_id ?? (selected.scope_type === 'project' ? selected.scope_id : null)
  return datasetsFor(props.library.datasets, project, folder?.id ?? api?.folder_id ?? null).filter(item =>
    inherited.value || (item.scope_type ?? 'global') === selected.scope_type && (item.scope_id ?? null) === selected.scope_id)
})

function own(item: Scope | Dataset) {
  return (item.scope_type ?? 'global') === scope.value.scope_type && (item.scope_id ?? null) === scope.value.scope_id
}

function clearVariable() {
  editable.value = null
  name.value = ''
  value.value = ''
  description.value = ''
  secret.value = false
  script.value = scripts[0].code
  samples.value = []
}

function clearHeader() {
  editableHeader.value = null
  headerName.value = ''
  headerValue.value = ''
  headerEnabled.value = true
  headerDescription.value = ''
}

function clearCsv() {
  csvId.value = undefined
  csvName.value = ''
  columns.value = ['phone', 'nickname']
  cells.value = [['', '']]
}

async function load() {
  const requestId = ++loadVersion
  loading.value = true
  try {
    const [result, headers] = await Promise.all([
      readPool(scope.value, inherited.value),
      readHeaderPool(scope.value, inherited.value),
    ])
    if (requestId !== loadVersion) return
    pool.value = result
    headerPool.value = headers
    if (category.value !== '全部' && !result.categories.includes(category.value)) category.value = '全部'
    if (!result.categories.includes(selectedCategory.value)) selectedCategory.value = '默认分类'
  } catch (failure) {
    if (requestId === loadVersion) error.value = describeError(failure)
  } finally {
    if (requestId === loadVersion) loading.value = false
  }
}

watch(selectedScope, () => {
  category.value = '全部'
  selectedCategory.value = '默认分类'
  suggestions.value = []
  chosen.value = []
  clearVariable()
  clearHeader()
  clearCsv()
})
watch([scope, inherited], () => { void load() }, { immediate: true })
watch(category, current => { if (current !== '全部') selectedCategory.value = current })
watch(tab, async item => {
  if (item !== 'ai' || modelsLoaded) return
  modelsLoaded = true
  try {
    models.value = (await request<Model[]>('/ai/model-configs')).filter(model => model.has_key)
    modelId.value = models.value[0]?.id ?? null
  } catch (failure) { modelsLoaded = false; error.value = describeError(failure) }
})

async function operation(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try { await action() }
  catch (failure) { error.value = failure instanceof Error && !(failure instanceof ApiError) ? failure.message : describeError(failure) }
  finally { busy.value = false }
}

async function saveCategory() {
  if (!newCategory.value.trim()) return
  await operation(async () => {
    const response = await apiWrite<{ name: string }>('/pools/categories', 'POST', { ...scope.value, name: newCategory.value.trim() })
    newCategory.value = ''
    addingCategory.value = false
    await load()
    category.value = response.name
  })
}

function format(val: JsonScalar) {
  return typeof val === 'string' ? val : val === null ? 'null' : String(val)
}

function variableSummary(item: PoolVariable) {
  if (item.secret) return '••••'
  if (item.source_type === 'fixed') return format(item.value)
  return item.description.trim() || (item.rule ? rules[item.rule.kind] : '') || '动态生成'
}

function edit(item: PoolVariable) {
  if (!own(item) || item.id === null) return
  tab.value = item.source_type === 'ai' ? (item.rule ? 'random' : 'python') : item.source_type
  editable.value = item.id
  name.value = item.name
  value.value = item.secret ? '' : format(item.value)
  description.value = item.description
  secret.value = item.secret
  category.value = item.category
  selectedCategory.value = item.category
  ruleKind.value = item.rule?.kind ?? 'mobile_tw'
  min.value = item.rule?.minimum ?? 1000
  max.value = item.rule?.maximum ?? 9999
  script.value = item.script || scripts[0].code
  samples.value = []
}

function definition(source: 'fixed' | 'random' | 'python', allowTempName = false) {
  const varName = name.value.trim() || (allowTempName ? 'preview_var' : '')
  if (!/^[A-Za-z_][A-Za-z0-9_]{0,31}$/.test(varName)) throw new Error('变量名需以字母或下划线开头，最长 32 字符。')
  return {
    name: varName, source_type: source, description: description.value.trim(), secret: secret.value,
    ...(source === 'fixed' && !(editable.value && secret.value && value.value === '') ? {
      value: secret.value ? value.value : parseScalarInput(value.value),
    } : {}),
    ...(source === 'random' ? { rule: { kind: ruleKind.value, minimum: Number(min.value), maximum: Number(max.value) } } : {}),
    ...(source === 'python' ? { script: script.value } : {}),
  }
}

async function saveVariable() {
  const source = tab.value
  if (source !== 'fixed' && source !== 'random' && source !== 'python') return
  await operation(async () => {
    await apiWrite(editable.value ? '/pools/' + editable.value : '/pools', editable.value ? 'PUT' : 'POST',
      { ...scope.value, ...definition(source), category: selectedCategory.value })
    clearVariable()
    await load()
    emit('changed')
    notice.value = '已保存到当前变量池。'
  })
}

function editHeader(item: PoolHeader) {
  if (!own(item)) return
  editableHeader.value = item.id
  headerName.value = item.name
  headerValue.value = item.value
  headerEnabled.value = item.enabled
  headerDescription.value = item.description
}

async function saveHeader() {
  await operation(async () => {
    if (scope.value.scope_type === 'api') throw new Error('请选择全局、项目或模块来配置公共请求头。')
    const trimmedName = headerName.value.trim()
    const trimmedValue = headerValue.value.trim()
    if (!/^[A-Za-z][A-Za-z0-9_.-]{0,63}$/.test(trimmedName)) {
      throw new Error('请求头名称需以字母开头，仅含字母、数字、点、横线或下划线。')
    }
    if (!trimmedValue || trimmedValue.length > 2048 || !/^[!-~](?:[ -~]*[!-~])?$/.test(trimmedValue)) {
      throw new Error('请求头值需为非空可见 ASCII 字符（支持 {{变量名}}），最长 2048 字符。')
    }
    const payload = {
      ...scope.value,
      name: trimmedName,
      value: trimmedValue,
      enabled: headerEnabled.value,
      description: headerDescription.value.trim(),
    }
    await apiWrite(
      editableHeader.value ? '/pools/headers/' + editableHeader.value : '/pools/headers',
      editableHeader.value ? 'PUT' : 'POST',
      payload,
    )
    clearHeader()
    await load()
    emit('changed')
    notice.value = '已保存公共请求头。'
  })
}

async function toggleHeader(item: PoolHeader, enabled: boolean) {
  if (!own(item)) return
  await operation(async () => {
    await apiWrite('/pools/headers/' + item.id, 'PUT', {
      scope_type: item.scope_type,
      scope_id: item.scope_id,
      name: item.name,
      value: item.value,
      enabled,
      description: item.description,
    })
    if (editableHeader.value === item.id) headerEnabled.value = enabled
    await load()
    emit('changed')
    notice.value = enabled ? '已启用公共请求头。' : '已停用公共请求头。'
  })
}

async function deleteHeader(item: PoolHeader) {
  if (!own(item) || !await confirm('删除公共请求头「' + item.name + '」？')) return
  await operation(async () => {
    await apiWrite('/pools/headers/' + item.id, 'DELETE')
    if (editableHeader.value === item.id) clearHeader()
    await load()
    emit('changed')
  })
}

function preview() {
  const source = tab.value
  if (source !== 'random' && source !== 'python') return
  return operation(async () => {
    const inputs: unknown = source === 'python' ? JSON.parse(previewInputs.value || '{}') : {}
    const result = await apiWrite<{ samples: JsonScalar[] }>('/pools/preview', 'POST', { ...definition(source, true), samples: 1, inputs }, 10_000)
    samples.value = result.samples
  })
}

async function copyName(varName: string) {
  try { await navigator.clipboard.writeText('{{' + varName + '}}'); notice.value = '已复制变量引用。' }
  catch { error.value = '剪贴板不可用，请手动选中变量名复制。' }
}

async function deleteVariable(item: PoolVariable) {
  if (item.id === null || !own(item) || !await confirm('删除变量「' + item.name + '」？')) return
  return operation(async () => {
    await apiWrite('/pools/' + item.id, 'DELETE')
    if (editable.value === item.id) clearVariable()
    await load()
    emit('changed')
  })
}

async function generate() {
  if (!modelId.value || !consent.value || !prompt.value.trim()) return
  await operation(async () => {
    const result = await apiWrite<{ suggestions: Suggestion[] }>('/ai-var-rules', 'POST', {
      model_config_id: modelId.value, prompt: prompt.value.trim(), share_metadata: true,
    }, 250_000)
    suggestions.value = result.suggestions
    chosen.value = result.suggestions.map((_, index) => index)
  })
}

async function saveSuggestions() {
  await operation(async () => {
    const remaining: Suggestion[] = []
    const failures: string[] = []
    let saved = 0
    for (const [index, item] of suggestions.value.entries()) {
      if (!chosen.value.includes(index)) { remaining.push(item); continue }
      try {
        await apiWrite('/pools', 'POST', { ...scope.value, ...item.definition, category: selectedCategory.value })
        saved += 1
      } catch (failure) {
        remaining.push(item)
        failures.push(item.definition.name + ' ' + describeError(failure))
      }
    }
    suggestions.value = remaining
    chosen.value = []
    if (saved) { await load(); emit('changed'); notice.value = '已将 ' + saved + ' 个 AI 变量加入当前变量池。' }
    if (failures.length) error.value = failures.join('；')
  })
}

function fillRows(rows: DataRow[]) {
  columns.value = Object.keys(rows[0] ?? {})
  cells.value = rows.map(row => columns.value.map(key => format(row[key] ?? null)))
}

function openCsv(item: Dataset) {
  return operation(async () => {
    const result = await apiRead<Dataset & { rows: DataRow[] }>('/datasets/' + item.id)
    csvId.value = own(item) ? result.id : undefined
    csvName.value = result.name
    delimiter.value = result.delimiter ?? ','
    hasHeader.value = result.has_header ?? true
    readMode.value = result.read_mode ?? 'sequential'
    fillRows(result.rows)
  })
}

async function uploadCsv(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  await operation(async () => {
    if (file.size > 256 * 1024) throw new Error('CSV 文件最多 256 KiB。')
    const result = await apiWrite<{ rows: DataRow[] }>('/datasets/parse', 'POST', {
      format: 'csv', text: await file.text(), delimiter: delimiter.value, has_header: hasHeader.value,
    })
    if (!csvName.value.trim()) csvName.value = file.name.replace(/\.csv$/i, '').slice(0, 80)
    fillRows(result.rows)
    notice.value = '已解析 CSV 文件，核对后点击「保存数据集」。'
  })
}

function addColumn() {
  if (columns.value.length >= 24) return
  let index = columns.value.length + 1
  while (columns.value.includes('column_' + index)) index += 1
  columns.value.push('column_' + index)
  for (const row of cells.value) row.push('')
}

function deleteColumn(index: number) {
  if (columns.value.length <= 1) return
  columns.value.splice(index, 1)
  for (const row of cells.value) row.splice(index, 1)
}

function saveCsv() {
  return operation(async () => {
    if (scope.value.scope_type === 'api') throw new Error('请选择全局、项目或模块来保存 CSV 数据集。')
    const header = columns.value.map(column => column.trim())
    if (header.some(column => !/^[A-Za-z_][A-Za-z0-9_]{0,31}$/.test(column)) || new Set(header).size !== header.length || !cells.value.length) {
      throw new Error('请填写有效且不重复的列名，并保留至少一行数据。')
    }
    const rows = cells.value.map(row => Object.fromEntries(header.map((key, index) => [key, parseScalarInput(row[index] ?? '')])))
    const saved = await apiWrite<Dataset>(
      csvId.value ? '/datasets/' + csvId.value : '/datasets', csvId.value ? 'PUT' : 'POST', {
        ...scope.value, name: csvName.value.trim(), category: selectedCategory.value, rows,
        delimiter: delimiter.value, has_header: hasHeader.value, read_mode: readMode.value,
      },
    )
    csvId.value = saved.id
    emit('changed')
    notice.value = '已保存 CSV 数据集。'
  })
}

async function deleteCsv(item: Dataset) {
  if (!own(item) || !await confirm('删除数据集「' + item.name + '」？')) return
  return operation(async () => {
    await apiWrite('/datasets/' + item.id, 'DELETE')
    if (csvId.value === item.id) clearCsv()
    emit('changed')
  })
}

function saveOverride() {
  const key = overrideName.value.trim()
  if (!/^[A-Za-z_][A-Za-z0-9_]{0,31}$/.test(key)) { error.value = '请填写有效的变量名。'; return }
  emit('setOverride', key, parseScalarInput(overrideValue.value))
  overrideName.value = ''
  overrideValue.value = ''
  error.value = ''
}

function extractionPath(item: LiveExtraction) {
  return [
    props.library.collections.find(project => project.id === item.collection_id)?.name,
    props.library.folders.find(module => module.id === item.folder_id)?.name,
    props.scenarios.find(flow => flow.id === item.scenario_id)?.name,
    props.cases.find(api => api.id === item.case_id)?.name ?? '临时请求',
  ].filter(Boolean).join(' / ')
}
</script>

<template>
  <div class="wb-modal-bg" @click.self="!busy && emit('close')">
    <section class="wb-modal wb-pool-modal" role="dialog" aria-modal="true" aria-label="变量池与参数化中心">
      <header class="wb-modal-head">
        <div>
          <h2>变量池与公共请求头中心 · {{ scopeName }}</h2>
          <p class="wb-modal-subtitle">优先级：单接口 / 临时覆写 ＞ 模块 ＞ 项目 ＞ 全局（公共请求头按名称不区分大小写覆盖）</p>
        </div>
        <button type="button" class="icon-btn" :disabled="busy" aria-label="关闭变量池" @click="emit('close')">✕</button>
      </header>

      <div class="wb-modal-body">
        <div class="wb-pool-picker">
          <label class="wb-scope-picker">
            <strong>当前变量池作用域：</strong>
            <select class="select sm" v-model="selectedScope" aria-label="变量作用域" :disabled="busy">
              <option v-for="choice in scopes" :key="encodeScope(choice.scope)" :value="encodeScope(choice.scope)">{{ choice.label }}</option>
            </select>
          </label>
          <label class="api-inline-check">
            <input v-model="inherited" type="checkbox" :disabled="busy">
            显示含上级继承的生效清单
          </label>
        </div>

        <StatusMessage :message="error || notice" :tone="error ? 'error' : 'success'" />

        <div class="var-center-grid">
          <aside class="var-left-list" :aria-label="'分类和变量列表 ' + scopeName">
            <div class="cat-bar" aria-label="变量分类">
              <button class="cat-chip" type="button" :class="{ active: category === '全部' }" @click="category = '全部'">全部 ({{ pool.items.length }})</button>
              <button v-for="item in pool.categories" :key="item" class="cat-chip" type="button"
                :class="{ active: category === item }" @click="category = item">{{ item }}</button>
              <button v-if="scope.scope_type !== 'api'" class="cat-chip wb-new-category" type="button"
                :disabled="busy" @click="addingCategory = !addingCategory">+ 分类</button>
            </div>
            <div class="wb-var-list-content">
              <form v-if="addingCategory" class="api-actions" @submit.prevent="saveCategory">
                <input class="input sm" style="flex:1;" v-model="newCategory" maxlength="48" placeholder="输入分类名称" aria-label="分类名称" required>
                <button class="btn primary xs" type="submit" :disabled="busy">保存</button>
              </form>
              <p v-if="loading" class="api-muted" role="status">正在读取变量池…</p>
              <div v-else-if="!items.length" class="empty-state wb-empty-variable">
                <strong>当前分类暂无变量</strong>
                <p>可在右侧新增固定、随机、AI 或 Python 脚本变量。</p>
              </div>
              <div v-for="item in items" :key="item.name" class="wb-var-card">
                <div class="wb-var-card-row">
                  <span class="wb-var-dd-name">
                    <span class="scope-tag" :class="'sc-' + item.scope_type">{{ sourceLabels[item.source_type] }}</span>
                    <button type="button" class="wb-var-edit-name mono" :title="item.description || '点击编辑变量'"
                      :disabled="busy || item.id === null" @click="edit(item)" v-text="'{{' + item.name + '}}'"></button>
                  </span>
                  <span class="wb-var-card-actions">
                    <button class="icon-btn xs" type="button" :aria-label="'复制引用 ' + item.name" @click="copyName(item.name)">⧉</button>
                    <button v-if="item.id !== null" class="icon-btn xs" type="button" :disabled="busy"
                      :aria-label="'删除变量 ' + item.name" @click="deleteVariable(item)">✕</button>
                  </span>
                </div>
                <div class="wb-var-card-meta">
                  <span>分类：{{ item.category }}</span>
                  <span class="mono" :title="variableSummary(item)">
                    {{ item.source_type === 'fixed' && !item.secret ? '值：' + variableSummary(item) : variableSummary(item) }}
                  </span>
                </div>
              </div>
              <div v-if="inherited && pool.effective.length" class="wb-inherited-vars">
                <div>当前层级最终生效变量预览（含上级继承）：</div>
                <div v-for="item in pool.effective" :key="item.name" class="wb-var-card-meta">
                  <span class="wb-var-dd-name">
                    <span class="scope-tag" :class="'sc-' + item.scope_type">{{ scopeLabels[item.scope_type] }}</span>
                    <code class="mono" v-text="'{{' + item.name + '}}'"></code>
                    <span v-if="item.overrides" class="wb-override-note">覆盖{{ item.overrides }}同名</span>
                  </span>
                  <span class="mono" :title="variableSummary(item)">{{ variableSummary(item) }}</span>
                </div>
              </div>
            </div>
          </aside>

          <section class="var-right-box">
            <div class="sub-tabs" role="group" aria-label="变量配置类型">
              <button v-for="item in tabs" :key="item.id" class="sub-tab" type="button" :class="{ active: tab === item.id }"
                :aria-label="item.id === 'session' ? '提取与临时变量' : item.label" :disabled="busy"
                @click="tab = item.id; clearVariable(); clearHeader()">
                {{ item.label }}
                <span v-if="item.id === 'headers' && headerPool.effective.length" class="sub-cnt">{{ headerPool.effective.length }}</span>
              </button>
            </div>
            <div class="wb-var-form">
              <form v-if="tab === 'fixed' || tab === 'random' || tab === 'python'" class="api-stack" @submit.prevent="saveVariable">
                <div v-if="tab === 'python'" class="wb-sandbox-note">
                  安全沙箱提示：后端在受限子进程执行 Python 脚本（禁止文件/网络/系统命令，白名单标准库，单次超时 3 秒）。
                </div>
                <div class="form-2">
                  <label class="field">变量名 *
                    <input class="input sm mono" v-model="name" required maxlength="32" :disabled="busy"
                      :placeholder="tab === 'fixed' ? '如 channel_id' : tab === 'random' ? '如 reg_phone' : '如 custom_order_no'">
                  </label>
                  <label class="field">所属分类
                    <select class="select sm" v-model="selectedCategory" :disabled="busy">
                      <option v-for="item in pool.categories" :key="item">{{ item }}</option>
                    </select>
                  </label>
                </div>

                <label v-if="tab === 'fixed'" class="field">固定值 *
                  <input class="input sm mono" v-model="value" :type="secret ? 'password' : 'text'" maxlength="1024" :disabled="busy"
                    :placeholder="secret && editable ? '留空保留原值' : '输入固定字符串或数字'">
                </label>

                <template v-else-if="tab === 'random'">
                  <label class="field">内置动态规则（对标 JMeter 随机变量，每次循环自动刷新）
                    <select class="select sm" v-model="ruleKind" :disabled="busy">
                      <option v-for="(label, key) in rules" :key="key" :value="key">{{ label }}</option>
                    </select>
                  </label>
                  <div v-if="ruleKind === 'integer'" class="form-2">
                    <label class="field">最小值<input class="input sm" v-model.number="min" type="number" :disabled="busy"></label>
                    <label class="field">最大值<input class="input sm" v-model.number="max" type="number" :disabled="busy"></label>
                  </div>
                  <div class="wb-sample-bar">
                    <span>实时样例：<strong class="mono" style="color:var(--primary);">{{ samples.length ? format(samples[0] ?? null) : '点击右侧刷新生成' }}</strong></span>
                    <button class="btn secondary xs" type="button" :disabled="busy" @click="preview">↻ 刷新样例</button>
                  </div>
                </template>

                <template v-else>
                  <div class="api-actions">
                    <button v-for="item in scripts" :key="item.label" class="btn secondary xs" type="button" :disabled="busy"
                      @click="script = item.code">模板：{{ item.label }}</button>
                  </div>
                  <label class="field">Python 生成代码（将结果赋值给 result）
                    <textarea v-model="script" required rows="5" maxlength="4096" class="code-editor"
                      spellcheck="false" :disabled="busy" placeholder="result = str(uuid.uuid4())"></textarea>
                  </label>
                  <label class="field">预览输入变量（可选 JSON）
                    <input v-model="previewInputs" class="input sm mono" maxlength="12000" :disabled="busy">
                  </label>
                </template>

                <label class="field">备注说明
                  <input class="input sm" v-model="description" maxlength="200" :disabled="busy" placeholder="可选用途说明">
                </label>
                <label class="api-inline-check"><input v-model="secret" type="checkbox" :disabled="busy">设为敏感变量（加密存储并脱敏显示）</label>

                <div class="api-actions">
                  <button v-if="tab === 'python'" class="btn secondary sm" type="button" :disabled="busy || !script.trim()" @click="preview">▶ 试运行预览</button>
                  <button class="btn primary sm" type="submit" :disabled="busy || loading">{{ editable ? '保存修改' : '+ 加入当前变量池' }}</button>
                  <button v-if="editable" class="btn secondary sm" type="button" :disabled="busy" @click="clearVariable">取消编辑</button>
                  <span v-if="tab === 'python' && samples.length" style="font-size:12px;">
                    输出：<strong class="mono" style="color:var(--ok-fg);">{{ format(samples[0] ?? null) }}</strong>
                  </span>
                </div>
              </form>

              <section v-else-if="tab === 'headers'" class="api-stack">
                <p v-if="scope.scope_type === 'api'" class="wb-sandbox-note">
                  公共请求头仅支持配置在「全局」「项目」或「模块」层级；请在上方切换作用域，下方仍可预览当前接口继承到的全部公共请求头。
                </p>
                <form v-else class="api-stack" @submit.prevent="saveHeader">
                  <div class="form-2">
                    <label class="field">请求头名称 *
                      <input v-model="headerName" class="input sm mono" required maxlength="64" :disabled="busy"
                        placeholder="如 Authorization 或 X-Channel">
                    </label>
                    <label class="field">备注说明
                      <input v-model="headerDescription" class="input sm" maxlength="200" :disabled="busy"
                        placeholder="可选，如 登录态令牌 / 渠道标识">
                    </label>
                  </div>
                  <label class="field"><span v-pre>请求头值 *（支持引用 {{变量名}}）</span>
                    <input v-model="headerValue" class="input sm mono" required maxlength="2048" :disabled="busy"
                      placeholder="如 Bearer {{auth_token}} 或 application/json">
                  </label>
                  <div class="api-actions">
                    <label class="api-inline-check"><input v-model="headerEnabled" type="checkbox" :disabled="busy">启用此请求头</label>
                    <button class="btn primary sm" type="submit" :disabled="busy || loading">
                      {{ editableHeader ? '保存修改' : '+ 添加到当前层级' }}
                    </button>
                    <button v-if="editableHeader" class="btn secondary sm" type="button" :disabled="busy" @click="clearHeader">取消编辑</button>
                  </div>
                </form>

                <div v-if="scope.scope_type !== 'api'" class="api-stack" style="margin-top:4px;">
                  <strong style="font-size:12px;">当前层级已配置（{{ headerPool.items.length }}）</strong>
                  <table v-if="headerPool.items.length" class="kv-table">
                    <thead>
                      <tr>
                        <th style="width:32px;">启</th>
                        <th style="width:26%;">请求头</th>
                        <th>值</th>
                        <th style="width:20%;">说明</th>
                        <th style="width:72px;">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="item in headerPool.items" :key="item.id" :style="{ opacity: item.enabled ? 1 : 0.55 }">
                        <td>
                          <input type="checkbox" :checked="item.enabled" :disabled="busy"
                            :aria-label="'启停公共请求头 ' + item.name"
                            @change="toggleHeader(item, ($event.target as HTMLInputElement).checked)">
                        </td>
                        <td class="mono" style="font-weight:700;">{{ item.name }}</td>
                        <td class="mono" style="word-break:break-all;">{{ item.value }}</td>
                        <td class="api-muted">{{ item.description }}</td>
                        <td style="white-space:nowrap;">
                          <button class="btn ghost xs" type="button" :disabled="busy" @click="editHeader(item)">编辑</button>
                          <button class="icon-btn xs" type="button" :disabled="busy" :aria-label="'删除公共请求头 ' + item.name"
                            @click="deleteHeader(item)">✕</button>
                        </td>
                      </tr>
                    </tbody>
                  </table>
                  <p v-else class="api-muted">当前层级暂未配置公共请求头，添加后该层级下的所有接口都会自动继承。</p>
                </div>

                <div v-if="inherited" class="api-stack" style="margin-top:4px;padding-top:8px;border-top:1px dashed var(--border-strong);">
                  <strong style="font-size:12px;">最终生效公共请求头预览（含上级继承，{{ headerPool.effective.length }}）</strong>
                  <table v-if="headerPool.effective.length" class="kv-table">
                    <thead>
                      <tr>
                        <th style="width:62px;">来源</th>
                        <th style="width:28%;">请求头</th>
                        <th>生效值</th>
                        <th style="width:20%;">说明</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="item in headerPool.effective" :key="item.id">
                        <td><span class="scope-tag" :class="'sc-' + item.scope_type">{{ scopeLabels[item.scope_type] }}</span></td>
                        <td>
                          <span class="mono" style="font-weight:700;">{{ item.name }}</span>
                          <span v-if="item.overrides" class="wb-override-note" style="margin-left:4px;">覆盖{{ item.overrides }}同名</span>
                        </td>
                        <td class="mono" style="word-break:break-all;">{{ item.value }}</td>
                        <td class="api-muted">{{ item.description }}</td>
                      </tr>
                    </tbody>
                  </table>
                  <p v-else class="api-muted">当前层级及上级均暂无启用的公共请求头。</p>
                </div>
              </section>

              <section v-else-if="tab === 'ai'" class="api-stack">
                <div class="form-2">
                  <label class="field">使用模型
                    <select class="select sm" v-model="modelId" :disabled="busy">
                      <option :value="null">选择已配置的模型</option>
                      <option v-for="model in models" :key="model.id" :value="model.id">{{ model.name }} · {{ model.model_id }}</option>
                    </select>
                  </label>
                  <label class="field">所属分类
                    <select class="select sm" v-model="selectedCategory" :disabled="busy">
                      <option v-for="item in pool.categories" :key="item">{{ item }}</option>
                    </select>
                  </label>
                </div>
                <label class="field">用自然语言描述变量生成需求
                  <textarea v-model="prompt" class="textarea" maxlength="1200" rows="3" :disabled="busy"
                    placeholder="例如：我要测自动化注册，需要不重复的台湾 10 位测试手机号和 6 位数字验证码"></textarea>
                </label>
                <div class="api-actions">
                  <button class="btn flow sm" type="button" :disabled="busy || !modelId || !consent || !prompt.trim()" @click="generate">
                    ✨ AI 生成变量规则与样例
                  </button>
                  <label class="api-inline-check"><input v-model="consent" type="checkbox" :disabled="busy">同意发送给所选模型</label>
                </div>
                <label v-for="(item, index) in suggestions" :key="index" class="wb-pool-suggestion">
                  <input v-model="chosen" type="checkbox" :value="index" :disabled="busy" style="margin-top:3px;">
                  <div style="flex:1;display:grid;gap:4px;min-width:0;">
                    <div>
                      <strong class="mono" style="color:var(--primary);" v-text="'{{' + item.definition.name + '}}'"></strong>
                      <span class="api-muted"> · {{ item.definition.description }}</span>
                    </div>
                    <pre v-if="item.definition.script" class="wb-code-preview mono">{{ item.definition.script }}</pre>
                    <div style="font-size:11px;color:var(--ok-fg);">3 组样例：{{ item.samples.map(format).join(' / ') }}</div>
                  </div>
                </label>
                <div v-if="suggestions.length">
                  <button class="btn primary sm" type="button" :disabled="busy || !chosen.length" @click="saveSuggestions">✓ 将勾选变量一键加入当前变量池</button>
                </div>
              </section>

              <section v-else-if="tab === 'csv'" class="api-stack">
                <div class="api-section-heading">
                  <div class="api-actions">
                    <button v-for="item in csvList" :key="item.id" type="button" class="btn secondary xs"
                      :class="{ soft: csvId === item.id }" :disabled="busy" @click="openCsv(item)">
                      {{ item.name }} ({{ item.row_count }}行)
                    </button>
                    <span v-if="!csvList.length" class="api-muted">当前作用域暂无 CSV 数据集</span>
                  </div>
                  <div class="api-actions">
                    <label class="btn secondary xs wb-upload-label">
                      上传 .csv
                      <input type="file" class="wb-file-upload" accept=".csv,text/csv" :disabled="busy" @change="uploadCsv">
                    </label>
                    <button class="btn soft xs" type="button" :disabled="busy" @click="clearCsv">+ 新建表格</button>
                  </div>
                </div>
                <div class="api-columns">
                  <label class="field">数据集名称<input class="input sm" v-model="csvName" maxlength="80" placeholder="如 自动化注册测试数据" :disabled="busy"></label>
                  <label class="field">分隔符
                    <select class="select sm" v-model="delimiter" :disabled="busy">
                      <option value=",">逗号 (,)</option><option value=";">分号 (;)</option><option :value="'\t'">制表符</option><option value="|">竖线 (|)</option>
                    </select>
                  </label>
                  <label class="field">读取策略
                    <select class="select sm" v-model="readMode" :disabled="busy">
                      <option v-for="(label, key) in datasetModes" :key="key" :value="key">{{ label }}</option>
                    </select>
                  </label>
                </div>
                <div class="api-actions">
                  <label class="api-inline-check"><input v-model="hasHeader" type="checkbox" :disabled="busy">首行为表头</label>
                  <span class="api-muted">表头变量：
                    <code v-for="col in columns" :key="col" class="mono" style="color:var(--primary);margin-right:5px;" v-text="'{{' + col + '}}'"></code>
                  </span>
                </div>
                <div class="wb-csv-scroll">
                  <table class="kv-table">
                    <thead>
                      <tr>
                        <th style="width:28px;">#</th>
                        <th v-for="(_, index) in columns" :key="index">
                          <div style="display:flex;align-items:center;gap:3px;">
                            <input v-model="columns[index]" class="input mono" maxlength="32" :aria-label="'第 ' + (index + 1) + ' 列名称'" :disabled="busy">
                            <button class="icon-btn xs" type="button" :disabled="busy || columns.length <= 1" @click="deleteColumn(index)" aria-label="删除列">✕</button>
                          </div>
                        </th>
                        <th style="width:28px;"></th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="(row, i) in cells" :key="i">
                        <td style="color:var(--text-3);">{{ i + 1 }}</td>
                        <td v-for="(_, j) in columns" :key="j">
                          <input v-model="row[j]" class="input mono" maxlength="1024" :aria-label="'第 ' + (i + 1) + ' 行第 ' + (j + 1) + ' 列'" :disabled="busy">
                        </td>
                        <td><button class="icon-btn xs" type="button" :disabled="busy || cells.length <= 1" @click="cells.splice(i, 1)" aria-label="删除行">✕</button></td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <div class="api-actions">
                  <button class="btn secondary xs" type="button" :disabled="busy || cells.length >= 100" @click="cells.push(columns.map(() => ''))">+ 新增数据行</button>
                  <button class="btn secondary xs" type="button" :disabled="busy || columns.length >= 24" @click="addColumn">+ 新增列</button>
                  <button class="btn primary xs" type="button" :disabled="busy || scope.scope_type === 'api' || !csvName.trim()" @click="saveCsv">保存数据集</button>
                  <button v-if="csvId" class="btn danger xs" type="button" :disabled="busy"
                    @click="csvList.find(c => c.id === csvId) && deleteCsv(csvList.find(c => c.id === csvId)!)">删除当前数据集</button>
                </div>
              </section>

              <section v-else class="api-stack">
                <strong style="font-size:12px;">1. 接口后置提取变量（明文显示 · 标注精确来源路径）</strong>
                <table v-if="live.length" class="kv-table">
                  <thead><tr><th>变量名</th><th>提取值</th><th>来源接口与表达式</th><th style="width:68px;">定位</th></tr></thead>
                  <tbody>
                    <tr v-for="(item, index) in live" :key="index">
                      <td class="mono" style="font-weight:700;color:var(--flow-fg);" v-text="'{{' + item.name + '}}'"></td>
                      <td class="mono">{{ format(item.value) }}</td>
                      <td style="font-size:11px;">{{ extractionPath(item) }} <code class="mono api-muted">({{ item.field }})</code></td>
                      <td>
                        <button v-if="item.case_id" class="btn ghost xs" type="button" @click="emit('locate', item)">定位 ↗</button>
                      </td>
                    </tr>
                  </tbody>
                </table>
                <p v-else class="api-muted">运行带有后置提取的接口后，提取出的变量及来源路径会自动显示在这里。</p>

                <div class="api-section-heading" style="margin-top:6px;">
                  <strong style="font-size:12px;">2. 临时调试覆写（会话级最高优先级，刷新清空）</strong>
                  <button v-if="Object.keys(overrides).length" class="btn danger xs" type="button" @click="emit('clearOverrides')">清空临时覆写</button>
                </div>
                <form class="api-actions" @submit.prevent="saveOverride">
                  <input v-model="overrideName" class="input sm mono" style="flex:1;" aria-label="临时变量名" placeholder="变量名，如 auth_token" required maxlength="32">
                  <input v-model="overrideValue" class="input sm mono" style="flex:1.4;" aria-label="临时变量值" placeholder="临时覆盖值" maxlength="1024">
                  <button class="btn primary sm" type="submit">+ 覆写</button>
                </form>
                <table v-if="Object.keys(overrides).length" class="kv-table">
                  <thead><tr><th>变量名</th><th>临时覆写值</th><th style="width:30px;"></th></tr></thead>
                  <tbody>
                    <tr v-for="(val, key) in overrides" :key="key">
                      <td class="mono" style="color:var(--err-fg);font-weight:700;" v-text="'{{' + key + '}}'"></td>
                      <td class="mono">{{ format(val) }}</td>
                      <td><button class="icon-btn xs" type="button" :aria-label="'移除 ' + key" @click="emit('removeOverride', String(key))">✕</button></td>
                    </tr>
                  </tbody>
                </table>
              </section>
            </div>
          </section>
        </div>
      </div>

      <div class="wb-modal-foot">
        <span class="wb-modal-foot-note">支持固定值、公共请求头继承、JMeter 随机变量、AI 生成规则、Python 沙箱脚本与 CSV 数据集</span>
        <button class="btn primary sm" type="button" :disabled="busy" @click="emit('close')">完成</button>
      </div>
    </section>
  </div>
</template>