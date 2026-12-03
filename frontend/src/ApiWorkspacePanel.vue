<script setup lang="ts">
import { useApiConfirmation } from './apiConfirmation'
import { computed, ref, shallowRef, watch } from 'vue'
import StatusMessage from './shared/StatusMessage.vue'
import ApiResponseView from './ApiResponseView.vue'
import { ApiError, describeError } from './shared/session'
import {
  apiRead, apiWrite, downloadFile, outcomeLabels, timeLabel,
  type BugDraft, type RunRecord, type Workspace,
} from './apiWorkspace'

const props = defineProps<{ mode: 'runs' | 'bugs'; workspace: Workspace; runId?: number }>()
const emit = defineEmits<{ refresh: [] }>()
const confirm = useApiConfirmation()
const severityLabels = { fatal: '致命', major: '严重', normal: '一般' }
const runId = ref<number>()
const resultIndex = ref(0)
const olderRuns = shallowRef<RunRecord[]>([])
const initialLoaded = ref(true)
const noMoreRuns = ref(false)
const drafts = shallowRef<BugDraft[]>([])
const draftId = ref<number>()
const busy = ref(false)
const error = ref('')
const notice = ref('')
const runs = computed(() => [
  ...props.workspace.runs, ...olderRuns.value.filter(item => !props.workspace.runs.some(run => run.id === item.id)),
])
const selectedRun = computed(() => runs.value.find(item => item.id === runId.value) ?? runs.value[0])
const selectedStep = computed(() => selectedRun.value?.steps[resultIndex.value])
const selectedDraft = computed(() => drafts.value.find(item => item.id === draftId.value))

function selectRun(id?: number) {
  runId.value = id
  resultIndex.value = 0
  error.value = ''
  notice.value = ''
}

watch(() => props.runId, value => { if (value !== undefined) selectRun(value) }, { immediate: true })
watch(() => selectedRun.value?.id, () => { resultIndex.value = 0 })
watch(() => props.mode, value => {
  error.value = ''
  notice.value = ''
  if (value === 'bugs') void loadDrafts()
}, { immediate: true })

async function operation(callback: () => Promise<void>) {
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

async function loadOlderRuns() {
  const cursor = runs.value.at(-1)?.id
  if (!cursor) return
  await operation(async () => {
    const items = await apiRead<RunRecord[]>('/runs?before=' + cursor)
    olderRuns.value = [...olderRuns.value, ...items]
    noMoreRuns.value = items.length < 30
  })
}

async function createDraft() {
  const run = selectedRun.value
  if (!run || selectedStep.value?.result.status !== 'failed' || selectedStep.value.result.status_code === null) return
  await operation(async () => {
    const result = await apiWrite<BugDraft>('/bug-drafts', 'POST', {
      kind: 'run', source_id: run.id, step_number: resultIndex.value + 1,
    })
    notice.value = '已保存 Bug 草稿 #' + result.id + '。'
  })
}

async function loadDrafts() {
  await operation(async () => {
    drafts.value = await apiRead<BugDraft[]>('/bug-drafts')
    initialLoaded.value = false
    if (!drafts.value.some(item => item.id === draftId.value)) draftId.value = drafts.value[0]?.id
  })
}

async function deleteDraft() {
  const item = selectedDraft.value
  if (!item || !await confirm('删除 Bug 草稿「' + item.title + '」？')) return
  await operation(async () => {
    await apiWrite('/bug-drafts/' + item.id, 'DELETE')
    drafts.value = drafts.value.filter(draft => draft.id !== item.id)
    draftId.value = drafts.value[0]?.id
    notice.value = '已删除 Bug 草稿。'
  })
}

function downloadRun(run: RunRecord) {
  downloadFile('api-run-' + run.id + '.json', JSON.stringify(run, null, 2), 'application/json;charset=utf-8')
}
</script>

<template>
  <div class="api-stack">
    <StatusMessage :message="error || notice" :tone="error ? 'error' : 'success'" />
    <div v-if="mode === 'runs'" class="api-two-columns">
      <section class="surface api-card">
        <div class="api-section-heading"><h2>运行记录</h2><button class="button secondary" type="button" :disabled="busy" @click="emit('refresh')">刷新</button></div>
        <div v-if="runs.length" class="api-record-list">
          <button v-for="run in runs" :key="run.id" type="button" :aria-pressed="selectedRun?.id === run.id" @click="selectRun(run.id)">
            <strong>#{{ run.id }} · {{ run.name }}</strong>
            <span class="api-state" :data-state="run.status">{{ outcomeLabels[run.status] }}</span>
            <span class="api-muted">{{ timeLabel(run.created_at) }}</span>
          </button>
        </div>
        <p v-else class="api-muted">请求或场景运行后，执行证据会出现在这里。</p>
        <button v-if="runs.length >= 30 && !noMoreRuns" class="button secondary api-fit" type="button" :disabled="busy" @click="loadOlderRuns">加载较早记录</button>
      </section>
      <div v-if="selectedRun" class="api-stack">
        <section class="surface api-card">
          <h2>{{ selectedRun.name }}</h2>
          <p class="api-muted">{{ selectedRun.environment_name ?? '用例默认目标' }} · {{ selectedRun.steps.length }} 个执行结果</p>
          <div class="api-record-list">
            <button v-for="(step, index) in selectedRun.steps" :key="index" type="button" :aria-pressed="resultIndex === index" @click="resultIndex = index">
              <strong>{{ index + 1 }}. {{ step.name }}</strong><span class="api-state" :data-state="step.result.status">{{ outcomeLabels[step.result.status] }}</span>
            </button>
          </div>
          <div class="api-actions">
            <button class="button secondary" type="button" @click="downloadRun(selectedRun)">下载运行报告</button>
            <button v-if="selectedStep?.result.status === 'failed' && selectedStep.result.status_code !== null" class="button secondary" type="button" :disabled="busy" @click="createDraft">生成 Bug 草稿</button>
          </div>
        </section>
        <ApiResponseView :result="selectedStep?.result" />
      </div>
    </div>

    <div v-else class="api-two-columns">
      <section class="surface api-card">
        <div class="api-section-heading"><h2>Bug 草稿</h2><button class="button secondary" type="button" :disabled="busy" @click="loadDrafts">刷新</button></div>
        <p v-if="initialLoaded && busy" class="api-muted" role="status">正在读取草稿…</p>
        <p v-else-if="!drafts.length" class="api-muted">在运行记录或批量结果中，从有真实响应的失败步骤创建草稿。</p>
        <div v-else class="api-record-list">
          <button v-for="item in drafts" :key="item.id" type="button" :aria-pressed="draftId === item.id" :disabled="busy" @click="draftId = item.id">
            <strong>{{ item.title }}</strong><span class="api-muted">{{ timeLabel(item.created_at) }}</span>
          </button>
        </div>
      </section>
      <div v-if="selectedDraft" class="api-stack">
        <section class="surface api-card">
          <div class="api-section-heading"><h2>{{ selectedDraft.title }}</h2>
            <button class="button secondary api-danger" type="button" :disabled="busy" @click="deleteDraft">删除草稿</button>
          </div>
          <p class="api-muted">证据来源 {{ selectedDraft.source }}</p>
          <p v-if="selectedDraft.severity || selectedDraft.assignee" class="api-muted">
            <span v-if="selectedDraft.severity">严重程度 {{ severityLabels[selectedDraft.severity] }}</span>
            <span v-if="selectedDraft.assignee"> · 建议处理人 {{ selectedDraft.assignee }}</span>
          </p>
        </section>
        <ApiResponseView :result="selectedDraft.result" />
      </div>
    </div>
  </div>
</template>
