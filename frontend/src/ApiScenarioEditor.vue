<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { X } from '@lucide/vue'
import StatusMessage from './shared/StatusMessage.vue'
import ApiLoopResults from './ApiLoopResults.vue'
import ApiSplitPane from './ApiSplitPane.vue'
import { useApiConfirmation } from './apiConfirmation'
import { ApiError, describeError } from './shared/session'
import {
  apiWrite, datasetModes, datasetsFor, defaultJobTimeoutSeconds, type ApiCase, type DatasetReadMode, type Job, type Library,
  type LiveExtraction, type Scenario, type ScenarioStep, type TreeLocation,
} from './apiWorkspace'

const props = defineProps<{
  scenario: Scenario; cases: ApiCase[]; library: Library
  environmentId: number | null; disabled: boolean; importTicket?: number
}>()
const emit = defineEmits<{
  refresh: []; saved: [item: Scenario]; editCase: [item: ApiCase, flow: Scenario, index: number]
  newStep: [location: TreeLocation]; live: [values: LiveExtraction[]]
}>()

const name = ref('')
const confirm = useApiConfirmation()
const failurePolicy = ref<Scenario['failure_policy']>('stop')
const loopMode = ref<'single' | 'count' | 'csv'>('single')
const repeat = ref(1)
const datasetId = ref<number | null>(null)
const readMode = ref<DatasetReadMode | null>(null)
const steps = ref<ScenarioStep[]>([])
const dragging = ref<number>()
const job = shallowRef<Job>()
const jobId = ref<number>()
const pickerOpen = ref(false)
const selected = ref<number[]>([])
const projectFilter = ref<number | null>(null)
const search = ref('')
const error = ref('')
const notice = ref('')
const busy = ref(false)
const dirty = ref(false)
let stored = ''

const byCase = computed(() => new Map(props.cases.map(item => [item.id, item])))
const blocked = computed(() => props.disabled || busy.value)
const datasets = computed(() => datasetsFor(props.library.datasets, props.scenario.collection_id ?? null, props.scenario.folder_id ?? null))
const locationLabel = computed(() => [
  props.library.collections.find(item => item.id === props.scenario.collection_id)?.name,
  props.library.folders.find(item => item.id === props.scenario.folder_id)?.name,
].filter(Boolean).join(' / ') || '未归类')
const canRun = computed(() => steps.value.some(step => step.enabled !== false) && (loopMode.value !== 'csv' || datasetId.value !== null))
const candidates = computed(() => {
  const term = search.value.trim().toLowerCase()
  return props.cases.filter(item => item.flow_id !== props.scenario.id &&
    (projectFilter.value === null || item.collection_id === projectFilter.value) &&
    (item.name + ' ' + item.request.path + ' ' + item.request.method).toLowerCase().includes(term))
})

function applySaved(item: Scenario) {
  stored = JSON.stringify(item)
  name.value = item.name
  failurePolicy.value = item.failure_policy
  steps.value = item.steps.map(step => ({ ...step, enabled: step.enabled ?? true, wait_ms: step.wait_ms ?? 0 }))
  datasetId.value = item.dataset_id ?? null
  repeat.value = item.repeat ?? 1
  readMode.value = item.read_mode ?? null
  loopMode.value = datasetId.value !== null ? 'csv' : repeat.value > 1 ? 'count' : 'single'
  dirty.value = false
}

watch(() => props.scenario, item => { if (JSON.stringify(item) !== stored) applySaved(item) }, { immediate: true })
watch(() => props.importTicket, value => { if (value) pickerOpen.value = true }, { immediate: true })

async function operation(action: () => Promise<void>) {
  if (blocked.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try { await action() }
  catch (failure) { error.value = failure instanceof Error && !(failure instanceof ApiError) ? failure.message : describeError(failure) }
  finally { busy.value = false }
}

async function save() {
  const title = name.value.trim()
  if (!title) throw new Error('请填写流程名称。')
  const rounds = loopMode.value === 'single' ? 1 : Number(repeat.value)
  if (!Number.isSafeInteger(rounds) || rounds < 1 || rounds > 100) throw new Error('轮数需在 1 至 100 之间。')
  if (loopMode.value === 'csv' && !datasets.value.some(item => item.id === datasetId.value)) {
    throw new Error('请选择当前作用域的 CSV 数据集。')
  }
  const saved = await apiWrite<Scenario>('/scenarios/' + props.scenario.id, 'PUT', {
    name: title, steps: steps.value, failure_policy: failurePolicy.value, repeat: rounds,
    dataset_id: loopMode.value === 'csv' ? datasetId.value : null,
    read_mode: loopMode.value === 'csv' ? readMode.value : null,
  })
  applySaved(saved)
  emit('saved', saved)
  return saved
}

function saveOnly() {
  return operation(async () => { await save(); notice.value = '已保存业务流程。' })
}

function run() {
  if (!canRun.value) return
  return operation(async () => {
    const saved = await save()
    job.value = await apiWrite<Job>('/jobs', 'POST', {
      name: saved.name, scenario_id: saved.id, environment_id: props.environmentId,
      failure_policy: saved.failure_policy, repeat: saved.repeat, dataset_id: saved.dataset_id,
      read_mode: saved.read_mode, loop: true, timeout_seconds: defaultJobTimeoutSeconds,
    })
    jobId.value = job.value.id
  })
}

function reorder(from: number, to: number) {
  if (blocked.value || from === to || from < 0 || to < 0 || to >= steps.value.length) return
  const old = steps.value
  const updated = [...old]
  const moved = updated.splice(from, 1)[0]
  if (!moved) return
  updated.splice(to, 0, moved)
  steps.value = updated
  void operation(async () => {
    try { await save() }
    catch (failure) { steps.value = old; throw failure }
  })
}

function removeStep(index: number) {
  if (blocked.value) return
  const before = steps.value
  steps.value = before.filter((_, row) => row !== index)
  void operation(async () => {
    try { await save() }
    catch (failure) { steps.value = before; throw failure }
    emit('refresh')
  })
}

function startDrag(event: DragEvent, index: number) {
  if (blocked.value || !event.dataTransfer) {
    event.preventDefault()
    return
  }
  dragging.value = index
  event.dataTransfer.setData('application/x-testfusion-flow-step', String(index))
  event.dataTransfer.effectAllowed = 'move'
}

function dropStep(event: DragEvent, index: number) {
  if (dragging.value !== undefined && event.dataTransfer?.getData('application/x-testfusion-flow-step') === String(dragging.value)) {
    reorder(dragging.value, index)
  }
  dragging.value = undefined
}

function openStep(step: ScenarioStep, index: number) {
  const item = byCase.value.get(step.case_id)
  if (item) emit('editCase', item, props.scenario, index)
}

function requestAddress(step: ScenarioStep) {
  const request = byCase.value.get(step.case_id)?.request
  return request ? (request.origin ?? '') + request.path : ''
}

function create() {
  emit('newStep', { project_id: props.scenario.collection_id ?? null, module_id: props.scenario.folder_id ?? null, flow_id: props.scenario.id })
}

function names(step: ScenarioStep) {
  const request = byCase.value.get(step.case_id)?.request
  if (!request) return []
  const input = [request.path, request.query, request.headers, request.json_body, request.form_body, request.raw_body, request.auth, request.cookies]
  return [...new Set([...JSON.stringify(input).matchAll(/\{\{([A-Za-z_][A-Za-z0-9_]{0,31})\}\}/g)].map(match => match[1]))]
}

function outputs(step: ScenarioStep) {
  return [...new Set([
    ...Object.keys(step.extract ?? {}), ...Object.keys(step.extract_headers ?? {}),
    ...(step.extraction_rules ?? []).map(rule => rule.name),
    ...(byCase.value.get(step.case_id)?.request.extract ?? []).map(rule => rule.name),
  ])]
}

async function addExisting() {
  const ids = [...selected.value]
  if (!ids.length || ids.length + steps.value.length > 30) return
  await operation(async () => {
    const saved = await save()
    const config = { flow_id: saved.id, case_ids: ids }
    type Result = { requires_confirmation: boolean; missing_variables?: string[]; flow?: Scenario }
    let reply = await apiWrite<Result>('/tree/flow-import', 'POST', config)
    if (reply.requires_confirmation) {
      if (!await confirm('目标模块缺少变量 ' + (reply.missing_variables ?? []).join('、') + '。继续引入？')) return
      reply = await apiWrite<Result>('/tree/flow-import', 'POST', { ...config, confirm_missing: true })
    }
    if (reply.flow) {
      applySaved(reply.flow)
      emit('saved', reply.flow)
      emit('refresh')
    }
    selected.value = []
    pickerOpen.value = false
  })
}
</script>

<template>
  <div class="wb-flow-panel">
    <header class="flow-topbar">
      <div class="wb-flow-title">
        <span class="pill flow">⚡ 业务流程</span>
        <input class="req-name-edit" v-model="name" maxlength="80" aria-label="流程名称" :disabled="blocked" @input="dirty = true">
        <span class="pill neutral wb-location-path" :title="locationLabel">{{ locationLabel }}</span>
      </div>
      <div class="wb-flow-actions">
        <button type="button" class="btn secondary sm" aria-label="新建步骤" :disabled="blocked || steps.length >= 30" @click="create">+ 新建步骤</button>
        <button type="button" class="btn secondary sm" aria-label="引入已有接口" :disabled="blocked || steps.length >= 30"
          @click="pickerOpen = true">⇢ 引入已有接口</button>
        <select class="select sm" v-model="loopMode" aria-label="循环方式" :disabled="blocked" @change="dirty = true">
          <option value="single">单次运行</option><option value="count">循环次数</option><option value="csv">绑定 CSV 数据集</option>
        </select>
        <input v-if="loopMode !== 'single'" class="input sm" v-model.number="repeat" type="number" min="1" max="100" step="1"
          aria-label="轮数" :disabled="blocked" @input="dirty = true">
        <template v-if="loopMode === 'csv'">
          <select class="select sm" v-model="datasetId" aria-label="流程数据集" :disabled="blocked" @change="dirty = true">
            <option :value="null">选择数据集</option>
            <option v-for="item in datasets" :key="item.id" :value="item.id">{{ item.name }} ({{ item.row_count }}行)</option>
          </select>
          <select v-if="datasetId !== null" class="select sm" v-model="readMode" aria-label="读取策略" :disabled="blocked" @change="dirty = true">
            <option :value="null">使用数据集设置</option><option v-for="(label, key) in datasetModes" :key="key" :value="key">{{ label }}</option>
          </select>
        </template>
        <select class="select sm" v-model="failurePolicy" aria-label="步骤失败后" :disabled="blocked" @change="dirty = true">
          <option value="stop">失败立即终止</option><option value="continue">失败继续执行</option>
        </select>
        <button v-if="dirty" type="button" class="btn secondary sm" :disabled="blocked" @click="saveOnly">保存</button>
        <button type="button" class="btn primary sm" aria-label="一键运行" :disabled="blocked || !canRun"
          @click="run">▶ 一键运行整条链路</button>
      </div>
    </header>
    <StatusMessage :message="error || notice" :tone="error ? 'error' : 'success'" class="wb-flow-message" />

    <ApiSplitPane class="flow-split" storage-key="flow" :initial="54" :minimum="32" :maximum="72" label="调节步骤编排与运行结果的宽度">
      <template #left>
        <section class="flow-steps-pane" aria-label="流程步骤编排">
          <h3 class="pane-title">流程步骤编排（共 {{ steps.length }} 步 · 支持拖拽调序，点击接口名直接编辑）</h3>
          <ol class="flow-steps-list">
            <li v-if="!steps.length" class="empty-state">
              <strong>当前流程暂无步骤</strong>
              <p>点击「+ 新建步骤」「⇢ 引入已有接口」，或将左侧单接口拖入业务流程。</p>
            </li>
            <li v-for="(step, index) in steps" :key="step.case_id + '-' + index" class="step-card"
              :class="{ disabled: step.enabled === false }"
              @dragover.prevent @drop.prevent="dropStep($event, index)">
              <div class="step-top">
                <span class="drag-handle" :draggable="!blocked" tabindex="0" :aria-label="'调整步骤 ' + (index + 1) + ' 顺序'"
                  title="拖动或使用上下方向键调整步骤顺序" @dragstart="startDrag($event, index)" @dragend="dragging = undefined"
                  @keydown.up.prevent="reorder(index, index - 1)" @keydown.down.prevent="reorder(index, index + 1)">⋮⋮</span>
                <span class="step-badge">{{ index + 1 }}</span>
                <input v-model="step.enabled" type="checkbox" :disabled="blocked" :aria-label="'启用步骤 ' + (index + 1)" @change="dirty = true">
                <span class="method" :class="'m-' + byCase.get(step.case_id)?.request.method">{{ byCase.get(step.case_id)?.request.method }}</span>
                <button type="button" class="wb-step-link tree-text" :title="byCase.get(step.case_id)?.name"
                  :aria-label="byCase.get(step.case_id)?.name" @click="openStep(step, index)">
                  {{ byCase.get(step.case_id)?.name ?? '接口不可用' }} ↗
                </button>
                <label class="api-inline-check">等待(ms)
                  <input v-model.number="step.wait_ms" class="input sm" type="number" min="0" max="10000" step="1" :disabled="blocked"
                    :aria-label="'步骤 ' + (index + 1) + ' 等待毫秒'" @input="dirty = true">
                </label>
                <button class="icon-btn xs" type="button" :disabled="blocked" :aria-label="'移除步骤 ' + (index + 1)" @click="removeStep(index)">✕</button>
              </div>
              <div class="mono wb-step-path">{{ requestAddress(step) }}</div>
              <div v-if="names(step).length || outputs(step).length" class="api-actions">
                <span v-for="variable in names(step)" :key="'in' + variable" class="pill neutral" v-text="'引用 {{' + variable + '}}'"></span>
                <span v-for="variable in outputs(step)" :key="'out' + variable" class="pill flow" v-text="'提取 {{' + variable + '}} → 传递下游'"></span>
              </div>
            </li>
          </ol>
        </section>
      </template>
      <template #right>
        <section class="flow-result-pane" aria-label="链路执行结果">
          <h3 class="pane-title">链路执行结果与变量传递追踪</h3>
          <ApiLoopResults v-if="jobId" :job-id="jobId" embedded @rerun="jobId = $event" @live="emit('live', $event)" @finished="emit('refresh')" />
          <div v-else class="resp-body">
            <div class="empty-state"><strong>等待运行流程</strong>
              <p>点击「▶ 一键运行整条链路」，查看每个步骤的响应及提取变量如何代入下一步。</p>
            </div>
          </div>
        </section>
      </template>
    </ApiSplitPane>

    <div v-if="pickerOpen" class="wb-modal-bg" @click.self="pickerOpen = false">
      <section class="wb-modal wb-picker-modal" role="dialog" aria-modal="true" aria-label="引入已有接口">
        <div class="wb-modal-head"><h2>引入已有接口到流程</h2><button class="icon-btn" type="button" aria-label="关闭" @click="pickerOpen = false"><X :size="16" /></button></div>
        <div class="wb-modal-body api-stack">
          <div class="api-columns">
            <label class="field">项目<select v-model="projectFilter"><option :value="null">全部项目</option><option v-for="item in library.collections" :key="item.id" :value="item.id">{{ item.name }}</option></select></label>
            <label class="field">搜索<input v-model="search" type="search" placeholder="名称、方法或路径"></label>
          </div>
          <StatusMessage :message="error" />
          <div v-if="candidates.length" class="api-check-list">
            <label v-for="item in candidates" :key="item.id">
              <input v-model="selected" type="checkbox" :value="item.id" :disabled="blocked || steps.length + selected.length >= 30 && !selected.includes(item.id)">
              <span class="method-badge" :data-method="item.request.method">{{ item.request.method }}</span>
              <strong class="tree-text" :title="item.name">{{ item.name }}</strong>
              <span class="api-muted">{{ library.folders.find(module => module.id === item.folder_id)?.name ?? '未指定模块' }}</span>
            </label>
          </div>
          <p v-else class="api-muted">没有匹配的接口。</p>
        </div>
        <div class="wb-modal-foot">
          <button class="api-btn secondary" type="button" :disabled="blocked" @click="pickerOpen = false">取消</button>
          <button class="btn primary sm" type="button" :disabled="blocked || !selected.length" @click="addExisting">确认加入步骤</button>
        </div>
      </section>
    </div>
  </div>
</template>
