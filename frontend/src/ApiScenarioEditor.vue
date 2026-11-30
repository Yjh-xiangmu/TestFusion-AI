<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { ArrowDown, ArrowUp, GitBranch, GripVertical, Play, Plus, Search, X } from '@lucide/vue'
import { ApiError, describeError } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'
import ApiResponseView from './ApiResponseView.vue'
import {
  apiWrite, fieldPath, outcomeLabels, type ApiCase, type Collection, type Extraction, type RunRecord, type Scenario,
} from './apiWorkspace'

type ChainStep = { key: number; caseId: number; rules: Extraction[] }
const props = defineProps<{
  cases: ApiCase[]; scenarios: Scenario[]; collections: Collection[]
  environmentId: number | null; environmentName?: string; disabled: boolean
}>()
const emit = defineEmits<{
  refresh: []; editCase: [item: ApiCase, variables: string[]]; recordRun: [run: RunRecord]; openRun: [run: RunRecord]
  summary: [title: string, count: number]
}>()
const stepLimit = 30
const scenarioId = ref<number>()
const name = ref('')
const policy = ref<Scenario['failure_policy']>('stop')
const steps = ref<ChainStep[]>([])
const pickerOpen = ref(true)
const filter = ref('')
const collectionId = ref<number | 'all'>('all')
const picked = ref<number[]>([])
const dragging = ref<number>()
const running = ref(false)
const busy = ref(false)
const error = ref('')
const notice = ref('')
const run = shallowRef<RunRecord>()
const resultIndex = ref(0)
let stepKey = 0

const caseById = computed(() => new Map(props.cases.map(item => [item.id, item])))
const disabled = computed(() => props.disabled || busy.value)
const signature = computed(() => JSON.stringify([name.value.trim(), policy.value,
  steps.value.map(step => [step.caseId, step.rules])]))
const savedSignature = ref(signature.value)
const dirty = computed(() => savedSignature.value !== signature.value)
const shownResult = computed(() => run.value?.steps[resultIndex.value]?.result)
const choices = computed(() => {
  const search = filter.value.trim().toLowerCase()
  return props.cases.filter(item => (collectionId.value === 'all' || item.collection_id === collectionId.value) &&
    (!search || (item.name + ' ' + item.request.method + ' ' + item.request.path).toLowerCase().includes(search)))
})
const preceding = computed(() => {
  const names = new Set<string>()
  return steps.value.map(step => {
    const before = [...names]
    const item = caseById.value.get(step.caseId)
    for (const rule of [...(item?.request.extract ?? []), ...step.rules]) {
      if (rule.name.trim()) names.add(rule.name.trim())
    }
    return before
  })
})

watch([name, () => steps.value.length], () => emit('summary', name.value.trim(), steps.value.length), { immediate: true })

function readRules(step: Scenario['steps'][number]): Extraction[] {
  const all: Extraction[] = [
    ...Object.entries(step.extract ?? {}).map(([name, field]): Extraction => ({ name, source: 'json', field, secret: false })),
    ...Object.entries(step.extract_headers ?? {}).map(([name, field]): Extraction => ({ name, source: 'header', field, secret: false })),
    ...(step.extraction_rules ?? []),
  ]
  return Array.from(new Map(all.map(rule => [rule.name, { ...rule }])).values())
}

function openScenario(item?: Scenario) {
  if (dirty.value && !window.confirm('当前链路有未保存的修改，确认切换？')) return
  scenarioId.value = item?.id
  name.value = item?.name ?? ''
  policy.value = item?.failure_policy ?? 'stop'
  steps.value = item?.steps.map(step => ({ key: ++stepKey, caseId: step.case_id, rules: readRules(step) })) ?? []
  savedSignature.value = signature.value
  run.value = undefined
  resultIndex.value = 0
  picked.value = []
  pickerOpen.value = !steps.value.length
  error.value = ''
  notice.value = ''
}

function canAppend(count: number) {
  return !busy.value && count > 0 && steps.value.length + count <= stepLimit
}

function appendCases(ids: number[]) {
  if (!canAppend(ids.length)) return false
  steps.value.push(...ids.map(caseId => ({ key: ++stepKey, caseId, rules: [] })))
  if (steps.value.length === ids.length) pickerOpen.value = false
  error.value = ''
  notice.value = ''
  return true
}

function appendPicked() {
  if (appendCases(picked.value)) {
    picked.value = []
    pickerOpen.value = false
  }
}

function editCase(id: number, index: number) {
  const item = caseById.value.get(id)
  if (item) emit('editCase', item, preceding.value[index] ?? [])
}

function move(from: number, to: number) {
  const step = steps.value[from]
  if (!step || to < 0 || to >= steps.value.length || from === to) return
  steps.value.splice(from, 1)
  steps.value.splice(to, 0, step)
}

function startDrag(event: DragEvent, key: number) {
  dragging.value = key
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', String(key))
  }
}

function dropOn(index: number) {
  if (!disabled.value && dragging.value !== undefined) {
    move(steps.value.findIndex(step => step.key === dragging.value), index)
  }
  dragging.value = undefined
}

function serializeRules(rules: Extraction[]) {
  const used = new Set<string>()
  return rules.map(rule => {
    const name = rule.name.trim()
    const field = rule.source === 'json' ? fieldPath(rule.field) : rule.field.trim()
    if (!/^[A-Za-z_][A-Za-z0-9_]{0,31}$/.test(name) || used.has(name)) throw new Error('同一步骤的提取变量名需有效且唯一。')
    if (rule.source === 'header' && !/^[A-Za-z][A-Za-z0-9_.-]{0,63}$/.test(field)) throw new Error('请填写有效的响应头名称。')
    used.add(name)
    return { ...rule, name, field }
  })
}

async function operation(callback: () => Promise<void>) {
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    await callback()
  } catch (failure) {
    error.value = failure instanceof ApiError ? describeError(failure) : failure instanceof Error ? failure.message : '链路操作失败。'
  } finally {
    busy.value = false
  }
}

async function persist() {
  const first = steps.value[0]
  if (!first) throw new Error('请先加入接口请求。')
  const id = scenarioId.value
  if (id !== undefined && !dirty.value) return id
  const title = name.value.trim() || ((caseById.value.get(first.caseId)?.name ?? '接口') + '链路').slice(0, 80)
  const item = await apiWrite<Scenario>(id === undefined ? '/scenarios' : '/scenarios/' + id, id === undefined ? 'POST' : 'PUT', {
    name: title, failure_policy: policy.value,
    steps: steps.value.map(step => ({ case_id: step.caseId, extraction_rules: serializeRules(step.rules) })),
  })
  scenarioId.value = item.id
  name.value = item.name
  savedSignature.value = signature.value
  return item.id
}

async function saveScenario() {
  await operation(async () => {
    await persist()
    notice.value = '已保存链路。'
    emit('refresh')
  })
}

async function runScenario() {
  await operation(async () => {
    const id = await persist()
    emit('refresh')
    running.value = true
    try {
      const reply = await apiWrite<RunRecord>('/scenarios/' + id + '/run', 'POST', {
        environment_id: props.environmentId, timeout_ms: 60_000,
      }, 65_000)
      run.value = reply
      resultIndex.value = 0
      emit('recordRun', reply)
      emit('refresh')
    } finally {
      running.value = false
    }
  })
}

async function deleteScenario() {
  const id = scenarioId.value
  if (id === undefined || !window.confirm('删除「' + name.value + '」？历史结果仍可查看。')) return
  await operation(async () => {
    await apiWrite('/scenarios/' + id, 'DELETE')
    savedSignature.value = signature.value
    openScenario()
    emit('refresh')
  })
}

defineExpose({ appendCases, canAppend })
</script>

<template>
  <div class="api-chain-layout">
    <aside class="surface api-card" aria-label="已保存链路">
      <div class="api-section-heading"><h2>接口链路</h2>
        <button class="button secondary" type="button" :disabled="disabled" @click="openScenario()"><Plus :size="14" aria-hidden="true" /> 新建</button>
      </div>
      <div v-if="scenarios.length" class="api-record-list">
        <button v-for="item in scenarios" :key="item.id" type="button" :disabled="disabled" :aria-pressed="item.id === scenarioId" @click="openScenario(item)">
          <strong>{{ item.name }}</strong><span class="api-muted">{{ item.steps.length }} 个请求</span>
        </button>
      </div>
      <p v-else class="api-muted">保存后的链路会出现在这里。</p>
    </aside>

    <div class="api-stack">
      <StatusMessage :message="error || notice" :tone="error ? 'error' : 'success'" />
      <section class="surface api-card" aria-label="编排接口链路">
        <div class="api-section-heading">
          <h2 class="api-heading-icon"><GitBranch :size="17" aria-hidden="true" /> 链路编排</h2>
          <div class="api-actions">
            <button class="button secondary" type="button" :disabled="disabled || !steps.length" @click="saveScenario">保存链路</button>
            <button class="button primary" type="button" :disabled="disabled || !steps.length" @click="runScenario">
              <Play :size="15" aria-hidden="true" /> {{ running ? '运行中…' : '运行链路' }}
            </button>
          </div>
        </div>
        <div class="api-columns">
          <label class="field">链路名称<input v-model="name" maxlength="80" :disabled="disabled" placeholder="例如 登录、创建订单、查询结果"></label>
          <label class="field">步骤失败后<select v-model="policy" :disabled="disabled"><option value="stop">停止后续步骤</option><option value="continue">继续执行</option></select></label>
        </div>
        <div class="api-section-heading">
          <p class="api-muted">{{ steps.length }} 个请求 · {{ environmentName || '使用各请求默认目标' }}</p>
          <div class="api-actions">
            <button v-if="scenarioId" class="button secondary api-danger" type="button" :disabled="disabled" @click="deleteScenario">删除链路</button>
            <button class="button secondary" type="button" :disabled="disabled || steps.length >= stepLimit" :aria-expanded="pickerOpen" @click="pickerOpen = !pickerOpen">
              <Plus :size="14" aria-hidden="true" /> 添加请求
            </button>
          </div>
        </div>

        <div v-if="pickerOpen" class="api-chain-picker api-stack">
          <div class="api-columns">
            <label class="field">筛选集合<select v-model="collectionId" :disabled="disabled">
              <option value="all">全部请求</option><option v-for="item in collections" :key="item.id" :value="item.id">{{ item.name }}</option>
            </select></label>
            <label class="field">搜索请求<span class="api-search"><Search :size="14" aria-hidden="true" /><input v-model="filter" :disabled="disabled" type="search" placeholder="名称、方法或路径"></span></label>
          </div>
          <div v-if="choices.length" class="api-check-list">
            <label v-for="item in choices" :key="item.id">
              <input v-model="picked" type="checkbox" :value="item.id" :disabled="disabled || (steps.length + picked.length >= stepLimit && !picked.includes(item.id))">
              <span class="api-method" :data-method="item.request.method">{{ item.request.method }}</span><strong>{{ item.name }}</strong>
              <code class="api-muted">{{ item.request.path }}</code>
            </label>
          </div>
          <p v-else class="api-muted">{{ cases.length ? '未找到匹配的请求。' : '可在「请求调试」新建请求并点「加入链路」。' }}</p>
          <button type="button" class="button primary api-fit" :disabled="disabled || !canAppend(picked.length)" @click="appendPicked">加入选中的请求（{{ picked.length }}）</button>
        </div>

        <ol v-if="steps.length" class="api-chain-steps">
          <li v-for="(step, index) in steps" :key="step.key" class="api-row api-chain-step" @dragover.prevent @drop.prevent="dropOn(index)">
            <div class="api-chain-step-head">
              <span class="api-chain-order" :draggable="!disabled" title="拖动调整顺序" @dragstart="startDrag($event, step.key)" @dragend="dragging = undefined">
                <GripVertical :size="15" aria-hidden="true" />{{ index + 1 }}
              </span>
              <div class="api-stack api-chain-step-title">
                <strong><span class="api-method" :data-method="caseById.get(step.caseId)?.request.method">{{ caseById.get(step.caseId)?.request.method }}</span>
                  {{ caseById.get(step.caseId)?.name ?? '用例已不可用' }}</strong>
                <code class="api-muted">{{ caseById.get(step.caseId)?.request.path }}</code>
              </div>
              <div class="api-actions">
                <button class="button secondary" type="button" :disabled="disabled || !caseById.has(step.caseId)" @click="editCase(step.caseId, index)">编辑请求</button>
                <button class="icon-button" type="button" :disabled="disabled || index === 0" :aria-label="'上移步骤 ' + (index + 1)" @click="move(index, index - 1)"><ArrowUp :size="14" /></button>
                <button class="icon-button" type="button" :disabled="disabled || index === steps.length - 1" :aria-label="'下移步骤 ' + (index + 1)" @click="move(index, index + 1)"><ArrowDown :size="14" /></button>
                <button class="icon-button" type="button" :disabled="disabled" :aria-label="'移除步骤 ' + (index + 1)" @click="steps.splice(index, 1)"><X :size="14" /></button>
              </div>
            </div>
            <p v-if="preceding[index]?.length" class="api-muted">可用的前置变量
              <code v-for="variable in preceding[index]" :key="variable" class="api-inline-code" v-text="'{{' + variable + '}}'"></code>
            </p>
            <details class="api-stack">
              <summary>提取变量给后续步骤{{ step.rules.length ? '（' + step.rules.length + '）' : '' }}</summary>
              <p v-if="caseById.get(step.caseId)?.request.extract?.length" class="api-muted">
                请求自带提取规则 · {{ caseById.get(step.caseId)?.request.extract?.map(item => item.name).join('、') }}
              </p>
              <div v-for="(rule, ruleIndex) in step.rules" :key="ruleIndex" class="api-row">
                <div class="api-columns">
                  <label class="field">变量名<input v-model="rule.name" maxlength="32" :disabled="disabled" placeholder="access_token"></label>
                  <label class="field">从哪里提取<select v-model="rule.source" :disabled="disabled"><option value="json">响应 JSON</option><option value="header">响应头</option></select></label>
                  <label class="field">字段或头名称<input v-model="rule.field" maxlength="128" :disabled="disabled" :placeholder="rule.source === 'json' ? '$.data.token' : 'Location'"></label>
                </div>
                <div class="api-actions">
                  <label class="api-inline-check"><input v-model="rule.secret" type="checkbox" :disabled="disabled"> 敏感值</label>
                  <button class="button secondary" type="button" :disabled="disabled" @click="step.rules.splice(ruleIndex, 1)">移除规则</button>
                </div>
              </div>
              <button class="button secondary api-fit" type="button" :disabled="disabled || step.rules.length >= 16"
                @click="step.rules.push({ name: '', field: '', source: 'json', secret: false })">添加提取规则</button>
            </details>
          </li>
        </ol>
      </section>

      <div v-if="run || running" class="api-two-columns">
        <section class="surface api-card" aria-label="链路本次结果">
          <div class="api-section-heading"><h2>本次执行</h2>
            <button v-if="run" class="button secondary" type="button" @click="run && emit('openRun', run)">查看历史记录</button>
          </div>
          <p v-if="running" class="api-muted" role="status">正在按顺序发送请求…</p>
          <template v-else-if="run">
            <p class="api-muted">{{ outcomeLabels[run.status] }} · 实际执行 {{ run.steps.length }} 个步骤</p>
            <div class="api-record-list">
              <button v-for="(item, index) in run.steps" :key="index" type="button" :aria-pressed="resultIndex === index" @click="resultIndex = index">
                <strong>{{ index + 1 }}. {{ item.name }}</strong><span class="api-state" :data-state="item.result.status">{{ outcomeLabels[item.result.status] }}</span>
              </button>
            </div>
          </template>
        </section>
        <ApiResponseView :result="shownResult" :running="running" />
      </div>
    </div>
  </div>
</template>
