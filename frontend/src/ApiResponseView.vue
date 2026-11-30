<script setup lang="ts">
import { computed, ref } from 'vue'
import { Bug, Copy } from '@lucide/vue'
import { outcomeLabels, type RunResult } from './apiWorkspace'

const props = defineProps<{
  result?: RunResult
  running?: boolean
  canDraftBug?: boolean
  busy?: boolean
}>()

const emit = defineEmits<{ createBug: [] }>()

const view = ref<'body' | 'headers' | 'assertions' | 'variables' | 'request'>('body')
const copyNotice = ref('')

const formattedBody = computed(() => {
  const content = props.result?.body || ''
  if (!props.result?.body_truncated && content) {
    try { return JSON.stringify(JSON.parse(content), null, 2) } catch { return content }
  }
  return content
})

const isJsonBody = computed(() => {
  if (!formattedBody.value || props.result?.body_truncated) return false
  try { JSON.parse(formattedBody.value); return true } catch { return false }
})

function escapeHtml(raw: string) {
  return raw.replace(/&/g, '&').replace(/</g, '<').replace(/>/g, '>').replace(/"/g, '"')
}

const highlightedBody = computed(() => {
  const safe = escapeHtml(formattedBody.value)
  if (!isJsonBody.value) return safe
  return safe.replace(
    /("(\\u[a-zA-Z0-9]{4}|\\[^u]|[^\\]|[^&])*?"(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+\-]?\d+)?)/g,
    match => {
      let cls = 'jn'
      if (match.startsWith('"')) cls = match.endsWith(':') ? 'jk' : 'js'
      else if (match === 'true' || match === 'false') cls = 'jb'
      else if (match === 'null') cls = 'jl'
      return `<span class="${cls}">${match}</span>`
    },
  )
})

const assertionStats = computed(() => {
  const list = props.result?.assertions ?? []
  const passed = list.filter(item => item.passed).length
  return { passed, total: list.length, hasFailure: passed < list.length }
})

const extractedCount = computed(() => Object.keys(props.result?.extracted ?? {}).length)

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
    <div class="resp-strip">
      <div v-if="running" class="ctx-group">
        <span class="api-pill blue"><span class="api-dot"></span>正在发送请求…</span>
      </div>
      <template v-else-if="result">
        <div class="ctx-group" style="font-size:12.5px;">
          <span class="api-pill" :class="statusTone">
            <span class="api-dot"></span>
            {{ result.status_code !== null ? 'HTTP ' + result.status_code : outcomeLabels[result.status] }}
          </span>
          <span style="color:var(--muted);">耗时 <strong>{{ result.duration_ms }} ms</strong></span>
          <span style="color:var(--muted);">大小 <strong>{{ sizeText }}</strong></span>
          <span v-if="assertionStats.total" class="api-pill" :class="assertionStats.hasFailure ? 'red' : 'teal'">
            断言 {{ assertionStats.passed }}/{{ assertionStats.total }} {{ assertionStats.hasFailure ? '失败' : '通过' }}
          </span>
          <span v-else class="api-pill" :class="result.status === 'completed' ? 'teal' : 'red'">
            {{ outcomeLabels[result.status] }}
          </span>
        </div>
        <button v-if="canDraftBug && result.status === 'failed' && result.status_code !== null"
          type="button" class="api-btn danger sm" :disabled="busy" @click="emit('createBug')">
          <Bug :size="14" aria-hidden="true" /> 失败一键转 Bug 草稿
        </button>
      </template>
      <div v-else class="ctx-group">
        <span class="api-pill neutral">等待发送</span>
        <span style="font-size:12px;color:var(--muted);">填写接口地址与参数后点击上方「发送」查看实时响应</span>
      </div>
    </div>

    <template v-if="result && !running">
      <div class="sub-tabs" role="group" aria-label="响应视图">
        <button type="button" class="sub-tab" :class="{ active: view === 'body' }" @click="view = 'body'">Body</button>
        <button type="button" class="sub-tab" :class="{ active: view === 'headers' }" @click="view = 'headers'">
          Headers <span v-if="result.response_headers?.length" class="sub-cnt">{{ result.response_headers.length }}</span>
        </button>
        <button type="button" class="sub-tab" :class="{ active: view === 'assertions' }" @click="view = 'assertions'">
          断言详情 <span v-if="assertionStats.total" class="sub-cnt">{{ assertionStats.passed }}/{{ assertionStats.total }}</span>
        </button>
        <button type="button" class="sub-tab" :class="{ active: view === 'variables' }" @click="view = 'variables'">
          提取变量 <span v-if="extractedCount" class="sub-cnt">{{ extractedCount }}</span>
        </button>
        <button type="button" class="sub-tab" :class="{ active: view === 'request' }" @click="view = 'request'">实际请求</button>
      </div>

      <div class="resp-body">
        <div v-if="result.error" class="info-box amber" style="margin-bottom:10px;" role="alert">{{ result.error }}</div>

        <template v-if="view === 'body'">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:7px;">
            <span style="font-size:11.5px;color:var(--subtle);">{{ result.content_type || '响应正文' }}{{ result.body_truncated ? '（已截断预览）' : '' }}</span>
            <div class="ctx-group">
              <span v-if="copyNotice" style="font-size:11.5px;color:var(--teal);">{{ copyNotice }}</span>
              <button v-if="formattedBody" type="button" class="api-btn secondary xs" @click="copyBody">
                <Copy :size="12" aria-hidden="true" /> 复制正文
              </button>
            </div>
          </div>
          <pre v-if="formattedBody" class="json-pre" tabindex="0" v-html="highlightedBody"></pre>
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
              <strong style="font-size:12.5px;display:block;margin-bottom:6px;">本次提取的临时变量（已自动写入当前会话，后续接口可直接引用）</strong>
              <table class="kv-table">
                <thead><tr><th style="width:190px;">变量名</th><th>提取值</th></tr></thead>
                <tbody>
                  <tr v-for="(val, name) in result.extracted" :key="name">
                    <td class="mono" style="font-weight:700;color:var(--accent-text);" v-text="'{{' + name + '}}'"></td>
                    <td class="mono" style="word-break:break-all;">{{ display(val) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-if="result.variables_used?.length">
              <strong style="font-size:12.5px;display:block;margin-bottom:6px;">本次请求引用的变量</strong>
              <table class="kv-table">
                <thead><tr><th style="width:190px;">变量名</th><th>来源</th><th>类型</th></tr></thead>
                <tbody>
                  <tr v-for="item in result.variables_used" :key="item.name">
                    <td class="mono">{{ item.name }}</td>
                    <td>{{ item.source }}</td>
                    <td><span class="api-pill" :class="item.secret ? 'amber' : 'neutral'" style="font-size:11px;">{{ item.secret ? '敏感值' : '明文' }}</span></td>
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

    <div v-else-if="!running" class="wb-empty">
      <strong>尚未发送请求</strong>
      <p>在上方填写 URL、参数、请求头或 JSON 请求体后点击「发送」；若配置了「后置提取」，提取出的 Token/ID 会自动写入变量作用域供后续接口复用。</p>
    </div>
  </section>
</template>