<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import ApiBugDialog from './ApiBugDialog.vue'
import StatusMessage from './shared/StatusMessage.vue'
import { describeError } from './shared/session'
import {
  apiRead, apiWrite, formatResponseBody, highlightResponseBody, outcomeLabels,
  type BugSource, type Job, type JobReport, type JobStep, type LiveExtraction,
} from './apiWorkspace'

const props = defineProps<{ jobId: number; embedded?: boolean }>()
const emit = defineEmits<{ rerun: [id: number]; live: [values: LiveExtraction[]]; finished: [] }>()
const report = shallowRef<JobReport>()
const selected = shallowRef<JobStep>()
const bugSource = shallowRef<BugSource>()
const offset = ref(0)
const busy = ref(false)
const loading = ref(false)
const error = ref('')
const notice = ref('')
let timer: number | undefined
let version = 0
let previousStatus: Job['status'] | undefined
const page = 30
const active = computed(() => !report.value || ['queued', 'running'].includes(report.value.job.status))
const rows = computed(() => {
  const grouped = new Map<number, JobStep[]>()
  for (const step of report.value?.steps ?? []) {
    const list = grouped.get(step.row_number) ?? []
    list.push(step)
    grouped.set(step.row_number, list)
  }
  return [...grouped]
})

async function load(quiet = false) {
  if (loading.value) return
  const stamp = ++version
  loading.value = true
  if (!quiet) error.value = ''
  try {
    const reply = await apiRead<JobReport>('/jobs/' + props.jobId + '?live=true&offset=' + offset.value)
    if (stamp !== version) return
    report.value = reply
    selected.value = reply.steps.find(step =>
      step.row_number === selected.value?.row_number && step.step_number === selected.value?.step_number,
    )
    emit('live', reply.steps.flatMap(step => step.live_extractions ?? []))
    if (previousStatus && ['queued', 'running'].includes(previousStatus) && !active.value) emit('finished')
    previousStatus = reply.job.status
  } catch (failure) {
    if (stamp === version) error.value = describeError(failure)
  } finally {
    if (stamp === version) loading.value = false
  }
}

async function rerun(row: number) {
  if (active.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const job = await apiWrite<Job>('/jobs/' + props.jobId + '/rows/' + row + '/rerun', 'POST')
    emit('rerun', job.id)
  } catch (failure) { error.value = describeError(failure) }
  finally { busy.value = false }
}

function createBug(step: JobStep) {
  bugSource.value = {
    kind: 'job', source_id: props.jobId, row_number: step.row_number, step_number: step.step_number,
    name: step.name, result: step.result,
  }
}

function changePage(amount: number) {
  offset.value = Math.max(0, offset.value + amount)
  selected.value = undefined
  void load()
}

function isFailure(step: JobStep) {
  return step.result.status === 'failed' || step.result.status === 'error'
}

function responseParts(step: JobStep) {
  const body = formatResponseBody(step.result.body, step.result.body_truncated)
  return highlightResponseBody(body.text, body.json)
}

watch(() => props.jobId, () => {
  version += 1
  loading.value = false
  report.value = undefined
  selected.value = undefined
  previousStatus = undefined
  notice.value = ''
  offset.value = 0
  void load()
}, { immediate: true })
onMounted(() => { timer = window.setInterval(() => { if (!error.value && active.value) void load(true) }, 1400) })
onUnmounted(() => { version += 1; if (timer !== undefined) window.clearInterval(timer) })
</script>

<template>
  <section class="resp-body wb-iterations" aria-label="循环迭代与步骤结果">
    <StatusMessage :message="error || notice" :tone="error ? 'error' : 'success'" />
    <template v-if="report">
      <div class="api-section-heading wb-iteration-summary" role="status">
        <strong v-if="active">{{ outcomeLabels[report.job.status] }} · 已处理 {{ report.job.finished_steps }} / {{ report.job.total }} 步</strong>
        <strong v-else-if="!embedded">共执行 {{ report.job.finished_steps }} 次迭代 · 通过
          <span class="wb-ok">{{ report.job.counts.passed ?? 0 }}</span> / 失败
          <span class="wb-error">{{ (report.job.counts.failed ?? 0) + (report.job.counts.error ?? 0) }}</span>
        </strong>
        <button v-if="error" class="btn secondary xs" type="button" :disabled="loading" @click="load()">刷新</button>
      </div>
      <progress :class="{ 'wb-visually-hidden': !active }" :value="report.job.finished_steps" :max="report.job.total" aria-label="接口执行进度"></progress>
      <p v-if="report.job.message" class="api-muted">{{ report.job.message }}</p>
      <div v-for="[row, steps] in rows" :key="row">
        <div v-if="embedded" class="api-section-heading wb-iteration-summary wb-round-heading">
          <strong>第 {{ row }} 轮执行</strong>
          <button v-if="!active" class="btn secondary xs" type="button" :disabled="busy" @click="rerun(row)">单次重跑</button>
        </div>
        <article v-for="step in steps" :key="step.step_number" class="iter-card">
          <div v-if="step.result.skipped" class="wb-iteration-skip">Step {{ step.step_number }} · {{ step.name }}（已跳过）</div>
          <template v-else>
            <div class="iter-head">
              <button class="wb-iteration-toggle" type="button" :aria-expanded="selected === step"
                @click="selected = selected === step ? undefined : step">
                <template v-if="embedded">
                  <span class="step-badge">{{ step.step_number }}</span><strong>{{ step.name }}</strong>
                </template>
                <strong v-else>#{{ row }}</strong>
                <span v-if="embedded" class="pill" :class="isFailure(step) ? 'err' : 'ok'">
                  {{ step.result.status_code === null ? '' : 'HTTP ' + step.result.status_code + ' · ' }}{{ outcomeLabels[step.result.status] }}
                </span>
                <template v-else>
                  <span class="pill" :class="isFailure(step) ? 'err' : 'ok'">{{ outcomeLabels[step.result.status] }}</span>
                  <span class="pill neutral">{{ step.result.status_code === null ? '' : 'HTTP ' + step.result.status_code + ' · ' }}{{ step.result.duration_ms }}ms</span>
                  <code v-for="item in (step.result.variables_used ?? []).slice(0, 3)" :key="item.name" class="wb-variable-chip" :title="item.source">
                    {{ item.name }}={{ item.secret ? '••••' : item.value ?? 'null' }}
                  </code>
                </template>
                <small v-if="embedded" class="api-muted">
                  {{ step.result.duration_ms }}ms<template v-if="step.result.wait_ms"> (+等待{{ step.result.wait_ms }}ms)</template>
                </small>
              </button>
              <div class="wb-iteration-actions">
                <button v-if="!active && !embedded" class="btn secondary xs" type="button" :disabled="busy" @click="rerun(row)">单次重跑</button>
                <button v-if="step.result.status === 'failed' && step.result.status_code !== null" class="btn danger xs"
                  type="button" :disabled="busy" @click="createBug(step)">转 Bug</button>
              </div>
            </div>
            <div v-if="embedded || selected === step" class="iter-detail">
              <template v-if="selected === step && step.result.actual_request">
                <p class="api-muted"><strong>实际 URL：</strong><code class="mono">{{ step.result.actual_request.url }}</code></p>
                <div v-if="step.result.actual_request.body"><small class="api-muted">实际请求体</small>
                  <pre class="json-pre">{{ step.result.actual_request.body }}</pre>
                </div>
              </template>
              <div v-if="step.live_extractions?.length" class="wb-iteration-extract">
                ⇢ 提取并传递给下游
                <code v-for="item in step.live_extractions" :key="item.name" class="mono" :title="item.field"
                  v-text="'{{' + item.name + '}}=' + item.value"></code>
              </div>
              <p v-if="step.result.error" class="api-muted">{{ step.result.error }}</p>
              <div v-if="step.result.body">
                <small v-if="!embedded" class="api-muted">响应报文</small>
                <pre class="json-pre" :class="{ 'wb-iteration-preview': embedded && selected !== step }"><span
                  v-for="(part, index) in responseParts(step)" :key="index" :class="part.kind" v-text="part.text"></span></pre>
              </div>
            </div>
          </template>
        </article>
      </div>
      <div v-if="offset || report.job.finished_steps > page" class="api-actions">
        <button type="button" class="btn secondary xs" :disabled="!offset || loading" @click="changePage(-page)">上一页</button>
        <button type="button" class="btn secondary xs" :disabled="offset + page >= report.job.finished_steps || loading" @click="changePage(page)">下一页</button>
      </div>
    </template>
    <p v-else-if="loading" class="api-muted" role="status">正在读取执行进度…</p>
    <button v-else-if="error" class="btn secondary xs api-fit" type="button" :disabled="loading" @click="load()">重试读取</button>
    <ApiBugDialog v-if="bugSource" :source="bugSource" @close="bugSource = undefined"
      @saved="bugSource = undefined; notice = '已保存 Bug 草稿。'" />
  </section>
</template>
