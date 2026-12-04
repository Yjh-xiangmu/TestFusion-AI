<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import StatusMessage from './shared/StatusMessage.vue'
import ApiResponseView from './ApiResponseView.vue'
import { useApiConfirmation } from './apiConfirmation'
import { ApiError, describeError } from './shared/session'
import {
  apiRead, apiWrite, defaultJobTimeoutSeconds, downloadFile, outcomeLabels, timeLabel,
  type BugDraft, type Job, type JobReport, type JobStep, type Library, type Workspace,
} from './apiWorkspace'

type BatchConfig = {
  name: string
  case_ids: number[]
  collection_id: number | null
  scenario_id: number | null
  dataset_id: number | null
  environment_id: number | null
  failure_policy: 'stop' | 'continue'
  timeout_seconds: number
}

type RegressionTemplate = BatchConfig & { id: number }

const props = defineProps<{
  workspace: Workspace; library: Library; environmentId: number | null; project?: { id: number; label: string }
}>()
const emit = defineEmits<{ refresh: [] }>()
const confirm = useApiConfirmation()
const source = ref<'cases' | 'collection' | 'scenario'>('cases')
const title = ref('')
const caseIds = ref<number[]>([])
const search = ref('')
const collectionId = ref<number | null>(null)
const scenarioId = ref<number | null>(null)
const datasetId = ref<number | null>(null)
const jobEnvironmentId = ref<number | null>(props.environmentId)
const failurePolicy = ref<'stop' | 'continue'>('stop')
const timeoutSeconds = ref(defaultJobTimeoutSeconds)
const templates = shallowRef<RegressionTemplate[]>([])
const editingTemplateId = ref<number>()
const templatesLoading = ref(true)
const templatesError = ref('')
const jobs = shallowRef<Job[]>([])
const selectedId = ref<number>()
const report = shallowRef<JobReport>()
const stepId = ref('')
const offset = ref(0)
const busy = ref(false)
const loading = ref(true)
const error = ref('')
const notice = ref('')
const noMore = ref(false)
let poll: number | undefined
let detailVersion = 0
let reading = false
const pageSize = 30

watch(() => props.environmentId, id => {
  if (editingTemplateId.value === undefined) jobEnvironmentId.value = id
})
watch(() => props.project, project => {
  if (!project) return
  editingTemplateId.value = undefined
  source.value = 'collection'
  collectionId.value = project.id
  scenarioId.value = null
  datasetId.value = null
  title.value = project.label
}, { immediate: true })

const active = (job: Job) => job.status === 'queued' || job.status === 'running'
const selectedJob = computed(() => report.value?.job ?? jobs.value.find(job => job.id === selectedId.value))
const chosenStep = computed(() => report.value?.steps.find(step => idFor(step) === stepId.value) ?? report.value?.steps[0])
const editingTemplate = computed(() => templates.value.find(item => item.id === editingTemplateId.value))
const caseChoices = computed(() => {
  const value = search.value.trim().toLowerCase()
  return props.workspace.cases.filter(item => !value || (item.name + ' ' + item.request.path).toLowerCase().includes(value))
})
const plannedSteps = computed(() => {
  if (source.value === 'scenario') return props.workspace.scenarios.find(item => item.id === scenarioId.value)?.steps.length ?? 0
  if (source.value === 'collection') return props.workspace.cases.filter(item => collectionId.value !== null && item.collection_id === collectionId.value).length
  return props.workspace.cases.filter(item => caseIds.value.includes(item.id)).length
})
const selectedDataset = computed(() => props.library.datasets.find(item => item.id === datasetId.value))
const selectedEnvironment = computed(() => props.library.environments.find(item => item.id === jobEnvironmentId.value))
const missingCases = computed(() => source.value === 'cases' && plannedSteps.value !== caseIds.value.length)
const plannedCount = computed(() => plannedSteps.value * (selectedDataset.value?.row_count ?? 1))
const formReady = computed(() =>
  !!title.value.trim() && !missingCases.value &&
  (datasetId.value === null || !!selectedDataset.value) &&
  (jobEnvironmentId.value === null || selectedEnvironment.value?.authorized === true) &&
  Number.isInteger(timeoutSeconds.value) && timeoutSeconds.value >= 1 && timeoutSeconds.value <= 600 &&
  plannedCount.value >= 1 && plannedCount.value <= 200,
)

function idFor(step: JobStep) {
  return step.row_number + ':' + step.step_number
}

function explain(failure: unknown) {
  return failure instanceof ApiError ? describeError(failure) : failure instanceof Error ? failure.message : '操作失败。'
}

async function operation(callback: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    await callback()
  } catch (failure) {
    error.value = explain(failure)
  } finally {
    busy.value = false
  }
}

function batchConfig(): BatchConfig {
  return {
    name: title.value.trim(),
    case_ids: source.value === 'cases' ? [...caseIds.value] : [],
    collection_id: source.value === 'collection' ? collectionId.value : null,
    scenario_id: source.value === 'scenario' ? scenarioId.value : null,
    dataset_id: datasetId.value,
    environment_id: jobEnvironmentId.value,
    failure_policy: failurePolicy.value,
    timeout_seconds: Number(timeoutSeconds.value),
  }
}

async function readTemplates() {
  templatesLoading.value = true
  templatesError.value = ''
  try {
    templates.value = await apiRead<RegressionTemplate[]>('/jobs/templates')
  } catch (failure) {
    templatesError.value = explain(failure)
  } finally {
    templatesLoading.value = false
  }
}

function loadTemplate(template: RegressionTemplate) {
  error.value = ''
  notice.value = ''
  editingTemplateId.value = template.id
  source.value = template.scenario_id !== null ? 'scenario' : template.collection_id !== null ? 'collection' : 'cases'
  title.value = template.name
  caseIds.value = [...template.case_ids]
  search.value = ''
  collectionId.value = template.collection_id
  scenarioId.value = template.scenario_id
  datasetId.value = template.dataset_id
  jobEnvironmentId.value = template.environment_id
  failurePolicy.value = template.failure_policy
  timeoutSeconds.value = template.timeout_seconds
}

function clearMissingCases() {
  const current = new Set(props.workspace.cases.map(item => item.id))
  caseIds.value = caseIds.value.filter(id => current.has(id))
}

async function saveTemplate() {
  if (!formReady.value || templatesLoading.value) return
  await operation(async () => {
    const id = editingTemplateId.value
    const saved = await apiWrite<RegressionTemplate>(
      id === undefined ? '/jobs/templates' : '/jobs/templates/' + id,
      id === undefined ? 'POST' : 'PUT',
      batchConfig(),
    )
    templates.value = [saved, ...templates.value.filter(item => item.id !== saved.id)]
      .sort((first, second) => second.id - first.id)
    editingTemplateId.value = saved.id
    notice.value = '已保存回归模板「' + saved.name + '」。'
  })
}

async function deleteTemplate(template: RegressionTemplate) {
  if (!await confirm('删除回归模板「' + template.name + '」？')) return
  await operation(async () => {
    await apiWrite<void>('/jobs/templates/' + template.id, 'DELETE')
    templates.value = templates.value.filter(item => item.id !== template.id)
    if (editingTemplateId.value === template.id) editingTemplateId.value = undefined
    notice.value = '已删除回归模板。'
  })
}

function applyJobs(latest: Job[]) {
  const ids = new Set(latest.map(job => job.id))
  jobs.value = [...latest, ...jobs.value.filter(job => !ids.has(job.id))]
}

async function readReport(id: number, page: number) {
  const version = ++detailVersion
  const details = await apiRead<JobReport>('/jobs/' + id + '?offset=' + page)
  if (version !== detailVersion || selectedId.value !== id) return
  report.value = details
  offset.value = page
  if (!details.steps.some(step => idFor(step) === stepId.value)) stepId.value = ''
}

async function choose(id: number) {
  selectedId.value = id
  report.value = undefined
  stepId.value = ''
  offset.value = 0
  await readReport(id, 0)
}

async function refresh(quiet = false) {
  if (reading) return
  reading = true
  try {
    const pending = new Set(jobs.value.filter(active).map(job => job.id))
    const latest = await apiRead<Job[]>('/jobs')
    const finished = latest.some(job => pending.has(job.id) && !active(job))
    applyJobs(latest)
    if (selectedId.value === undefined && latest[0]) {
      await choose(latest[0].id)
    } else if (selectedId.value !== undefined) {
      const wasActive = report.value?.job
      await readReport(selectedId.value, offset.value)
      const current = report.value?.job
      if (!finished && wasActive && current && active(wasActive) && !active(current)) emit('refresh')
    }
    if (finished) emit('refresh')
  } catch (failure) {
    if (!quiet) error.value = explain(failure)
  } finally {
    loading.value = false
    reading = false
  }
}

async function moreJobs() {
  const cursor = jobs.value.at(-1)?.id
  if (!cursor) return
  await operation(async () => {
    const page = await apiRead<Job[]>('/jobs?before=' + cursor)
    const existing = new Set(jobs.value.map(job => job.id))
    jobs.value = [...jobs.value, ...page.filter(job => !existing.has(job.id))]
    noMore.value = page.length < pageSize
  })
}

async function showQueuedJob(job: Job) {
  applyJobs([job])
  notice.value = '任务 #' + job.id + ' 已加入队列。'
  await choose(job.id)
}

async function createJob() {
  if (!formReady.value) return
  await operation(async () => {
    const job = await apiWrite<Job>('/jobs', 'POST', batchConfig())
    await showQueuedJob(job)
  })
}

async function runTemplate(template: RegressionTemplate) {
  await operation(async () => {
    const job = await apiWrite<Job>('/jobs/templates/' + template.id + '/run', 'POST')
    await showQueuedJob(job)
  })
}

async function cancelJob() {
  const job = selectedJob.value
  if (!job || !await confirm('取消此任务？已经发送的请求可能继续完成。')) return
  await operation(async () => {
    const updated = await apiWrite<Job>('/jobs/' + job.id + '/cancel', 'POST')
    jobs.value = jobs.value.map(item => item.id === job.id ? updated : item)
    await readReport(job.id, offset.value)
    notice.value = updated.message ?? '已更新取消状态。'
  })
}

async function downloadReport() {
  const id = selectedId.value
  if (!id) return
  await operation(async () => {
    const payload = await apiRead<JobReport>('/jobs/' + id + '/report')
    downloadFile('api-job-' + id + '.json', JSON.stringify(payload, null, 2), 'application/json;charset=utf-8')
  })
}

async function draftBug() {
  const id = selectedId.value
  const step = chosenStep.value
  if (!id || !step || step.result.status !== 'failed' || step.result.status_code === null) return
  await operation(async () => {
    const draft = await apiWrite<BugDraft>('/bug-drafts', 'POST', {
      kind: 'job', source_id: id, row_number: step.row_number, step_number: step.step_number,
    })
    notice.value = '已保存 Bug 草稿 #' + draft.id + '。'
  })
}

function page(delta: -1 | 1) {
  const id = selectedId.value
  if (id !== undefined) void operation(() => readReport(id, Math.max(0, offset.value + delta * pageSize)))
}

onMounted(() => {
  void refresh()
  void readTemplates()
  poll = window.setInterval(() => {
    const current = selectedJob.value
    if (!busy.value && (jobs.value.some(active) || (current && active(current)))) void refresh(true)
  }, 2500)
})
onUnmounted(() => { if (poll !== undefined) window.clearInterval(poll) })
</script>

<template>
  <div class="api-stack">
    <StatusMessage :message="error || notice" :tone="error ? 'error' : 'success'" />

    <section class="surface api-card" aria-label="回归模板">
      <div class="api-section-heading">
        <h2>回归模板</h2>
        <button class="button secondary" type="button" :disabled="busy || templatesLoading"
          @click="readTemplates">刷新模板</button>
      </div>
      <StatusMessage :message="templatesError" tone="error" />
      <p v-if="templatesLoading" class="api-muted" role="status">正在读取回归模板…</p>
      <p v-else-if="!templatesError && !templates.length" class="api-muted">选好批量任务配置后可保存为回归模板。</p>
      <div v-else-if="templates.length" class="api-stack">
        <div v-for="template in templates" :key="template.id" class="api-row">
          <div class="api-section-heading">
            <strong>{{ template.name }}</strong>
            <div class="api-actions">
              <button class="button primary" type="button" :disabled="busy || templatesLoading"
                :aria-label="'运行模板 ' + template.name" @click="runTemplate(template)">运行模板</button>
              <button class="button secondary" type="button" :disabled="busy || templatesLoading"
                :aria-label="'编辑模板 ' + template.name" @click="loadTemplate(template)">编辑</button>
              <button class="button secondary api-danger" type="button" :disabled="busy || templatesLoading"
                :aria-label="'删除模板 ' + template.name" @click="deleteTemplate(template)">删除</button>
            </div>
          </div>
        </div>
      </div>
    </section>

    <div class="api-two-columns">
      <form class="surface api-card" @submit.prevent="createJob">
        <div class="api-section-heading">
          <h2>{{ editingTemplate ? '编辑回归模板' : '新建批量任务' }}</h2>
          <button v-if="editingTemplate" class="button secondary" type="button" :disabled="busy"
            @click="editingTemplateId = undefined">结束编辑</button>
        </div>
        <div class="api-columns">
          <label class="field">任务名称
            <input v-model="title" maxlength="80" required placeholder="例如 订单接口回归" :disabled="busy">
          </label>
          <label class="field">执行来源
            <select v-model="source" aria-label="执行来源" :disabled="busy">
              <option value="cases">指定用例</option>
              <option value="collection">项目</option>
              <option value="scenario">业务流程</option>
            </select>
          </label>
        </div>
        <div v-if="source === 'cases'" class="api-stack">
          <label class="field">搜索用例<input v-model="search" type="search" placeholder="名称或路径" :disabled="busy"></label>
          <div class="api-check-list">
            <label v-for="item in caseChoices" :key="item.id">
              <input v-model="caseIds" type="checkbox" :value="item.id" :disabled="busy || (caseIds.length >= 30 && !caseIds.includes(item.id))">
              <span class="api-method">{{ item.request.method }}</span><span>{{ item.name }}</span>
              <span v-if="caseIds.includes(item.id)" class="api-muted">第 {{ caseIds.indexOf(item.id) + 1 }} 项</span>
            </label>
          </div>
          <p v-if="!caseChoices.length" class="api-muted">{{ search ? '没有匹配的用例。' : '请先保存用例。' }}</p>
          <div v-if="missingCases" class="api-actions">
            <span class="api-muted">模板中的部分用例已删除。</span>
            <button class="button secondary" type="button" :disabled="busy" @click="clearMissingCases">清除已删除用例</button>
          </div>
        </div>
        <label v-else-if="source === 'collection'" class="field">执行项目
          <select v-model="collectionId" required :disabled="busy">
            <option :value="null" disabled>选择项目</option>
            <option v-if="collectionId !== null && !library.collections.some(item => item.id === collectionId)"
              :value="collectionId" disabled>原项目已删除，请重新选择</option>
            <option v-for="item in library.collections" :key="item.id" :value="item.id">{{ item.name }}</option>
          </select>
        </label>
        <label v-else class="field">业务流程
          <select v-model="scenarioId" aria-label="业务流程" required :disabled="busy">
            <option :value="null" disabled>选择业务流程</option>
            <option v-if="scenarioId !== null && !workspace.scenarios.some(item => item.id === scenarioId)"
              :value="scenarioId" disabled>原流程已删除，请重新选择</option>
            <option v-for="item in workspace.scenarios" :key="item.id" :value="item.id">{{ item.name }}</option>
          </select>
        </label>
        <div class="api-columns">
          <label class="field">任务执行环境
            <select v-model="jobEnvironmentId" :disabled="busy">
              <option :value="null">使用用例的授权目标</option>
              <option v-if="jobEnvironmentId !== null && !selectedEnvironment" :value="jobEnvironmentId" disabled>
                原环境已删除，请重新选择
              </option>
              <option v-for="item in library.environments" :key="item.id" :value="item.id" :disabled="!item.authorized">
                {{ item.name }}{{ item.authorized ? '' : '（目标未授权）' }}
              </option>
            </select>
          </label>
          <label class="field">数据集
            <select v-model="datasetId" aria-label="数据集" :disabled="busy">
              <option :value="null">无数据集（运行一轮）</option>
              <option v-if="datasetId !== null && !selectedDataset" :value="datasetId" disabled>
                原数据集已删除，请重新选择
              </option>
              <option v-for="item in library.datasets" :key="item.id" :value="item.id">{{ item.name }} · {{ item.row_count }} 行</option>
            </select>
          </label>
          <label class="field">遇到失败
            <select v-model="failurePolicy" :disabled="busy">
              <option value="stop">停止任务</option>
              <option value="continue">继续执行</option>
            </select>
          </label>
          <label class="field">任务时限（秒）
            <input v-model.number="timeoutSeconds" type="number" min="1" max="600" step="1" required :disabled="busy">
          </label>
        </div>
        <div class="api-actions">
          <button class="button primary" type="submit" :disabled="busy || !formReady">提交批量任务</button>
          <button class="button secondary" type="button" :disabled="busy || templatesLoading || !formReady"
            @click="saveTemplate">{{ editingTemplate ? '更新模板' : '保存为回归模板' }}</button>
          <span class="api-muted">计划 {{ plannedCount }} 次请求（上限 200）</span>
        </div>
      </form>

      <section class="surface api-card">
        <div class="api-section-heading">
          <h2>任务列表</h2>
          <button class="button secondary" type="button" :disabled="busy" @click="refresh()">刷新列表</button>
        </div>
        <p v-if="loading" class="api-muted" role="status">正在读取批量任务…</p>
        <p v-else-if="!jobs.length" class="api-muted">还没有批量执行记录。</p>
        <div v-else class="api-record-list">
          <button v-for="job in jobs" :key="job.id" type="button" :disabled="busy"
            :aria-pressed="job.id === selectedId" @click="operation(() => choose(job.id))">
            <strong>#{{ job.id }} · {{ job.name }}</strong><span class="api-state" :data-state="job.status">{{ outcomeLabels[job.status] }}</span>
            <span class="api-muted">{{ job.finished_steps }} / {{ job.total }} · {{ timeLabel(job.created_at) }}</span>
          </button>
        </div>
        <button v-if="jobs.length >= pageSize && !noMore" class="button secondary api-fit" type="button" :disabled="busy"
          @click="moreJobs">加载较早任务</button>
      </section>
    </div>

    <div v-if="selectedJob" class="api-two-columns">
      <section class="surface api-card">
        <div class="api-section-heading">
          <h2>{{ selectedJob.name }}</h2>
          <span class="api-state" :data-state="selectedJob.status">{{ outcomeLabels[selectedJob.status] }}</span>
        </div>
        <progress :value="selectedJob.finished_steps" :max="selectedJob.total" aria-label="批量任务进度"></progress>
        <p class="api-muted">{{ selectedJob.environment_name ?? '用例默认目标' }} · {{ selectedJob.dataset_name ?? '单轮' }} · {{ selectedJob.finished_steps }} / {{ selectedJob.total }} 次请求</p>
        <p class="api-muted">通过 {{ selectedJob.counts.passed ?? 0 }} · 失败 {{ selectedJob.counts.failed ?? 0 }} · 异常 {{ selectedJob.counts.error ?? 0 }} · 无断言响应 {{ selectedJob.counts.completed ?? 0 }}</p>
        <p v-if="selectedJob.message" class="api-muted" role="status">{{ selectedJob.message }}</p>
        <div class="api-actions">
          <button v-if="active(selectedJob) && !selectedJob.cancel_requested" class="button secondary api-danger" type="button"
            :disabled="busy" @click="cancelJob">取消任务</button>
          <button class="button secondary" type="button" :disabled="busy" @click="downloadReport">下载 JSON 报告</button>
          <button v-if="chosenStep?.result.status === 'failed' && chosenStep.result.status_code !== null"
            class="button secondary" type="button" :disabled="busy" @click="draftBug">生成 Bug 草稿</button>
        </div>
        <div v-if="report?.steps.length" class="api-record-list">
          <button v-for="step in report.steps" :key="idFor(step)" type="button" :aria-pressed="chosenStep === step" @click="stepId = idFor(step)">
            <strong>第 {{ step.row_number }} 行 · 步骤 {{ step.step_number }} · {{ step.name }}</strong>
            <span class="api-state" :data-state="step.result.status">{{ outcomeLabels[step.result.status] }}</span>
          </button>
        </div>
        <p v-else class="api-muted">当前没有已写入的步骤结果。</p>
        <div v-if="offset > 0 || selectedJob.finished_steps > pageSize" class="api-actions">
          <button class="button secondary" type="button" :disabled="busy || offset === 0" @click="page(-1)">上一页</button>
          <span class="api-muted">第 {{ Math.floor(offset / pageSize) + 1 }} 页</span>
          <button class="button secondary" type="button" :disabled="busy || offset + pageSize >= selectedJob.finished_steps"
            @click="page(1)">下一页</button>
        </div>
      </section>
      <ApiResponseView :result="chosenStep?.result" :running="active(selectedJob) && !chosenStep" />
    </div>
  </div>
</template>
