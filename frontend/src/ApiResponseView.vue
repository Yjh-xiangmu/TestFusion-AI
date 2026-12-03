<script setup lang="ts">
import { computed, ref } from 'vue'
import { formatResponseBody, highlightResponseBody, outcomeLabels, type JsonValue, type LiveExtraction, type RunResult } from './apiWorkspace'

const props = defineProps<{
  result?: RunResult
  running?: boolean
  canDraftBug?: boolean
  busy?: boolean
  live?: LiveExtraction[]
  workbench?: boolean
}>()

const emit = defineEmits<{ createBug: [] }>()

const view = ref<'body' | 'headers' | 'assertions' | 'variables' | 'request'>('body')
const copyNotice = ref('')

const body = computed(() => formatResponseBody(props.result?.body ?? '', props.result?.body_truncated))
const formattedBody = computed(() => body.value.text)
const highlightedBody = computed(() => highlightResponseBody(body.value.text, body.value.json))

const assertionStats = computed(() => {
  const list = props.result?.assertions ?? []
  const passed = list.filter(item => item.passed).length
  return { passed, total: list.length, hasFailure: passed < list.length }
})

const extracted = computed(() => {
  const values = new Map<string, JsonValue>(Object.entries(props.result?.extracted ?? {}))
  for (const item of props.live ?? []) values.set(item.name, item.value)
  return [...values.entries()]
})
const extractedCount = computed(() => extracted.value.length)

const statusTone = computed(() => {
  const code = props.result?.status_code
  if (code === null || code === undefined) return 'red'
  if (code < 300) return 'teal'
  if (code < 500) return 'amber'
  return 'red'
})

const sizeText = computed(() => {
  const bytes = props.result?.response_bytes
  if (bytes === null || bytes === undefined) return '未知'
  return bytes >= 1024 ? (bytes / 1024).toFixed(2) + ' KB' : bytes + ' B'
})

function display(value: unknown) {
  return typeof value === 'string' ? value : JSON.stringify(value) ?? '—'
}

const kindLabels: Record<string, string> = {
  status: 'HTTP 状态码',
  duration: '响应耗时',
  text: '包含文本',
  json_field: 'JSON 字段',
}

async function copyBody() {
  if (!formattedBody.value) return
  try {
    await navigator.clipboard.writeText(formattedBody.value)
    copyNotice.value = '已复制响应正文'
  } catch {
    copyNotice.value = '剪贴板不可用，请手动选中复制'
  }
  window.setTimeout(() => { copyNotice.value = '' }, 2200)
}
</script>

<template>
  <section class="resp-pane" role="region" aria-label="响应结果" :aria-busy="running">
    <div :class="workbench ? 'resp-head' : 'resp-strip'">
      <slot name="modes" />
      <div v-if="running" class="ctx-group">
        <span class="api-pill blue"><span class="api-dot"></span>正在发送请求…</span>
      </div>
      <template v-else-if="result">
        <div class="ctx-group" style="font-size:12.5px;">
          <span class="api-pill" :class="statusTone">
            <span class="api-dot"></span>
            {{ result.skipped ? '已跳过' : result.status_code !== null ? 'HTTP ' + result.status_code : outcomeLabels[result.status] }}
          </span>
          <span style="color:var(--muted);">耗时 <strong>{{ result.duration_ms }} ms</strong></span>
          <span v-if="result.wait_ms" class="api-muted">等待 {{ result.wait_ms }} ms</span>
          <span style="color:var(--muted);">大小 <strong>{{ sizeText }}</strong></span>
          <span v-if="assertionStats.total" class="api-pill" :class="assertionStats.hasFailure ? 'red' : 'teal'">
            断言 {{ assertionStats.passed }}/{{ assertionStats.total }} {{ assertionStats.hasFailure ? '失败' : '通过' }}
          </span>
          <span v-else class="api-pill" :class="result.status === 'completed' ? 'teal' : 'red'">
            {{ outcomeLabels[result.status] }}
          </span>
        </div>
        <button v-if="canDraftBug && result.status === 'failed' && result.status_code !== null"
          type="button" class="btn danger xs" :disabled="busy" @click="emit('createBug')">
          转 Bug 草稿
        </button>
      </template>
      <div v-else-if="!workbench" class="ctx-group">
        <span class="api-pill neutral">等待发送</span>
        <span style="font-size:12px;color:var(--muted);">填写接口地址后点击「发送请求」查看响应。</span>
      </div>
    </div>
    <div v-if="workbench && !result && !running" class="empty-state">
      <strong>等待发送请求</strong>
      <p>点击上方「▶ 发送」或「↻ 循环运行」查看响应报文、明文提取变量与断言结果。</p>
    </div>

    <template v-if="result && !running">
      <div class="sub-tabs" role="group" aria-label="响应视图">
        <button type="button" class="sub-tab" :class="{ active: view === 'body' }" @click="view = 'body'">响应体</button>
        <button type="button" class="sub-tab" :class="{ active: view === 'headers' }" @click="view = 'headers'">
          响应头 <span v-if="result.response_headers?.length" class="sub-cnt">{{ result.response_headers.length }}</span>
        </button>
        <button type="button" class="sub-tab" :class="{ active: view === 'variables' }" @click="view = 'variables'">
          提取变量 ({{ extractedCount }})
        </button>
        <button type="button" class="sub-tab" :class="{ active: view === 'assertions' }" @click="view = 'assertions'">
          断言 ({{ assertionStats.passed }}/{{ assertionStats.total }})
        </button>
        <button v-if="!workbench || view === 'request'" type="button" class="sub-tab" :class="{ active: view === 'request' }"
          @click="view = 'request'">实际请求</button>
      </div>

      <div class="resp-body">
        <div v-if="result.error" class="info-box amber" style="margin-bottom:10px;" role="alert">{{ result.error }}</div>

        <template v-if="view === 'body'">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:7px;">
            <button v-if="workbench && result.actual_request" class="wb-response-address mono" type="button"
              :title="result.actual_request.url" @click="view = 'request'">{{ result.actual_request.method }} {{ result.actual_request.url }}</button>
            <span v-else class="api-muted">{{ result.content_type || '响应正文' }}</span>
            <div class="ctx-group">
              <span v-if="result.body_truncated" class="api-muted">已截断预览</span>
              <span v-if="copyNotice" style="font-size:11.5px;color:var(--teal);">{{ copyNotice }}</span>
              <button v-if="formattedBody" type="button" class="btn secondary xs" @click="copyBody">{{ body.json ? '复制 JSON' : '复制正文' }}</button>
            </div>
          </div>
          <pre v-if="formattedBody" class="json-pre" tabindex="0" aria-label="响应正文"><span v-for="(part, index) in highlightedBody" :key="index" :class="part.kind" v-text="part.text"></span></pre>
          <p v-else style="font-size:12.5px;color:var(--subtle);">无响应正文</p>
        </template>

        <template v-else-if="view === 'headers'">
          <table v-if="result.response_headers?.length" class="kv-table">
            <thead><tr><th style="width:210px;">Header</th><th>值</th></tr></thead>
            <tbody>
              <tr v-for="(item, index) in result.response_headers" :key="index">
                <td class="mono">{{ item.name }}</td>
                <td class="mono" style="word-break:break-all;">{{ item.value }}</td>
              </tr>
            </tbody>
          </table>
          <p v-else style="font-size:12.5px;color:var(--subtle);">无响应头记录</p>
        </template>

        <template v-else-if="view === 'assertions'">
          <table v-if="result.assertions.length" class="kv-table">
            <thead><tr><th style="width:68px;">结果</th><th style="width:110px;">目标</th><th>字段</th><th>期望值</th><th>实际值</th><th>说明</th></tr></thead>
            <tbody>
              <tr v-for="(item, index) in result.assertions" :key="index">
                <td><span class="api-pill" :class="item.passed ? 'teal' : 'red'" style="font-size:11px;">{{ item.passed ? '通过' : '失败' }}</span></td>
                <td>{{ kindLabels[item.kind] ?? item.kind }}</td>
                <td class="mono">{{ item.field || '—' }}</td>
                <td class="mono">{{ display(item.expected) }}</td>
                <td class="mono" :style="{ fontWeight: 650, color: item.passed ? 'var(--teal)' : 'var(--red)' }">{{ display(item.actual) }}</td>
                <td style="color:var(--muted);">{{ item.message }}</td>
              </tr>
            </tbody>
          </table>
          <p v-else style="font-size:12.5px;color:var(--subtle);">当前接口未配置断言规则。</p>
        </template>

        <template v-else-if="view === 'variables'">
          <div class="api-stack">
            <div v-if="extractedCount">
              <strong style="font-size:12.5px;display:block;margin-bottom:6px;">本次提取的变量</strong>
              <table class="kv-table">
                <thead><tr><th style="width:190px;">变量名</th><th>提取值</th></tr></thead>
                <tbody>
                  <tr v-for="[name, val] in extracted" :key="name">
                    <td class="mono" style="font-weight:700;color:var(--accent-text);" v-text="'{{' + name + '}}'"></td>
                    <td class="mono" style="word-break:break-all;">{{ display(val) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-if="result.variables_used?.length">
              <strong style="font-size:12.5px;display:block;margin-bottom:6px;">本次请求引用的变量</strong>
              <table class="kv-table">
                <thead><tr><th style="width:160px;">变量名</th><th>来源</th><th>代入值</th></tr></thead>
                <tbody>
                  <tr v-for="item in result.variables_used" :key="item.name">
                    <td class="mono">{{ item.name }}</td>
                    <td>{{ item.source }}</td>
                    <td class="mono">{{ item.secret ? '••••' : display(item.value) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-if="!extractedCount && !result.variables_used?.length" style="font-size:12.5px;color:var(--subtle);">本次请求未引用或提取变量。</p>
          </div>
        </template>

        <template v-else>
          <template v-if="result.actual_request">
            <div style="margin-bottom:8px;">
              <span class="method-badge" :data-method="result.actual_request.method" style="margin-right:6px;">{{ result.actual_request.method }}</span>
              <code class="mono" style="font-size:12px;word-break:break-all;">{{ result.actual_request.url }}</code>
            </div>
            <pre class="json-pre" style="margin-bottom:8px;">{{ result.actual_request.headers.map(h => h.name + ': ' + h.value).join('\n') || '(无请求头)' }}</pre>
            <pre v-if="result.actual_request.body" class="json-pre">{{ result.actual_request.body }}</pre>
          </template>
          <p v-else style="font-size:12.5px;color:var(--subtle);">无实际请求记录。</p>
        </template>
      </div>
    </template>

    <div v-else-if="!running && !workbench" class="wb-empty">
      <strong>尚未发送请求</strong>
      <p>在上方填写 URL、参数、请求头或 JSON 请求体后点击「发送」；若配置了「后置提取」，提取出的 Token/ID 会自动写入变量作用域供后续接口复用。</p>
    </div>
  </section>
</template>
