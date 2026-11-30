<script setup lang="ts">
import { computed, ref } from 'vue'
import { Braces, Copy, Terminal } from '@lucide/vue'
import { outcomeLabels, type RunResult } from './apiWorkspace'

const props = defineProps<{ result?: RunResult; running?: boolean }>()
const views = [
  { id: 'body', label: '响应体' }, { id: 'headers', label: '响应头' },
  { id: 'assertions', label: '断言' }, { id: 'variables', label: '提取变量' }, { id: 'request', label: '实际请求' },
] as const
const view = ref<typeof views[number]['id']>('body')
const copyNotice = ref('')
const body = computed(() => {
  const content = props.result?.body || ''
  if (!props.result?.body_truncated && content) {
    try { return JSON.stringify(JSON.parse(content), null, 2) } catch { return content }
  }
  return content
})

function display(value: unknown) {
  return typeof value === 'string' ? value : JSON.stringify(value) ?? '—'
}

async function copyBody() {
  if (!body.value) return
  try {
    await navigator.clipboard.writeText(body.value)
    copyNotice.value = '已复制已脱敏的响应。'
  } catch {
    copyNotice.value = '无法访问剪贴板，可选择正文复制。'
  }
}
</script>

<template>
  <section class="surface response" role="region" aria-label="请求结果" :aria-busy="running">
    <header class="response-head">
      <h2><Braces :size="18" aria-hidden="true" /> 请求结果</h2>
      <span v-if="result && !running" class="result-state" :data-state="result.status" role="status" aria-label="测试结果">
        {{ outcomeLabels[result.status] }}
      </span>
    </header>
    <p v-if="running" class="response-empty" role="status">正在等待测试服务响应…</p>
    <template v-else-if="result">
      <p v-if="result.error" class="response-error" role="alert">{{ result.error }}</p>
      <dl class="response-metrics">
        <div><dt>HTTP</dt><dd>{{ result.status_code ?? '—' }}</dd></div>
        <div><dt>耗时</dt><dd>{{ result.duration_ms }} ms</dd></div>
        <div><dt>响应大小</dt><dd>{{ result.response_bytes === null || result.response_bytes === undefined ? '未知' : result.response_bytes + ' B' }}</dd></div>
      </dl>
      <div class="response-tabs" role="group" aria-label="响应视图">
        <button v-for="item in views" :key="item.id" type="button" :aria-pressed="view === item.id" @click="view = item.id; copyNotice = ''">{{ item.label }}</button>
      </div>
      <div v-if="view === 'body'">
        <div class="body-tools">
          <span>{{ result.content_type || '正文' }}</span>
          <button v-if="body" type="button" class="button secondary" @click="copyBody"><Copy :size="14" aria-hidden="true" /> 复制</button>
        </div>
        <p v-if="result.body_truncated" class="response-note">响应超出预览上限，已显示可保留的内容。</p>
        <pre aria-label="响应正文" tabindex="0">{{ body || '无响应正文' }}</pre>
        <p v-if="copyNotice" class="response-note" role="status">{{ copyNotice }}</p>
      </div>
      <dl v-else-if="view === 'headers' && result.response_headers?.length" class="response-list">
        <div v-for="(item, index) in result.response_headers" :key="index"><dt>{{ item.name }}</dt><dd>{{ item.value }}</dd></div>
      </dl>
      <ul v-else-if="view === 'assertions' && result.assertions.length" class="assertions">
        <li v-for="(item, index) in result.assertions" :key="index">
          <strong :data-pass="item.passed">{{ item.passed ? '通过' : '失败' }} · {{ item.field || ({ status: 'HTTP 状态码', duration: '耗时', text: '响应文本', json_field: 'JSON 字段' })[item.kind] }}</strong>
          <span>预期 {{ display(item.expected) }} · 实际 {{ display(item.actual) }}</span>
          <span>{{ item.message }}</span>
        </li>
      </ul>
      <div v-else-if="view === 'variables'" class="api-stack">
        <template v-if="result.variables_used?.length">
          <h3>本次使用的变量</h3>
          <dl class="response-list"><div v-for="item in result.variables_used" :key="item.name">
            <dt>{{ item.name }}</dt><dd>{{ item.source }}{{ item.secret ? ' · 敏感值' : '' }}</dd>
          </div></dl>
        </template>
        <template v-if="result.extracted && Object.keys(result.extracted).length">
          <h3>响应中提取的变量</h3>
          <dl class="response-list"><div v-for="(value, name) in result.extracted" :key="name"><dt>{{ name }}</dt><dd>{{ display(value) }}</dd></div></dl>
        </template>
        <p v-else-if="!result.variables_used?.length" class="response-note">本次执行未引用或提取变量。</p>
      </div>
      <template v-else-if="view === 'request' && result.actual_request">
        <pre aria-label="实际请求">{{ result.actual_request.method }} {{ result.actual_request.url }}
{{ result.actual_request.headers.map(item => item.name + ': ' + item.value).join('\n') }}

{{ result.actual_request.body }}</pre>
      </template>
      <p v-else class="response-note">本次执行暂无此项记录。</p>
    </template>
    <div v-else class="response-empty"><Terminal :size="26" aria-hidden="true" /> 发送请求后查看响应和断言结果。</div>
  </section>
</template>

<style scoped>
.response { min-width: 0; padding: 17px; }
.response-head, .body-tools { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
h2 { display: flex; align-items: center; gap: 8px; font-size: 16px; }
.result-state { font-size: 12px; font-weight: 650; color: var(--accent-text); }
.result-state[data-state="failed"], .result-state[data-state="error"], .response-error, [data-pass="false"] { color: var(--danger, #a6273c); }
.response-error, .response-note { margin: 12px 0; overflow-wrap: anywhere; }
.response-empty { min-height: 140px; display: flex; gap: 10px; align-items: center; justify-content: center; color: var(--muted); }
.response-metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; margin: 14px 0; }
.response-metrics div { border: 1px solid var(--line); background: var(--soft); padding: 9px; border-radius: 8px; }
dt, .body-tools, .response-note, .assertions span { font-size: 12px; color: var(--muted); }
dd { margin: 3px 0 0; overflow-wrap: anywhere; }
.response-metrics dd { font-weight: 650; }
.response-tabs { display: flex; flex-wrap: wrap; gap: 4px; padding: 4px 0 8px; border-bottom: 1px solid var(--line); margin-bottom: 12px; }
.response-tabs button { padding: 5px 8px; border: 0; background: transparent; color: var(--muted); border-radius: 5px; }
.response-tabs button[aria-pressed="true"] { background: var(--selected); color: var(--accent-text); font-weight: 650; }
pre { background: var(--soft); padding: 12px; margin: 9px 0 0; border: 1px solid var(--line); border-radius: 8px; overflow: auto; max-height: 390px; white-space: pre-wrap; overflow-wrap: anywhere; font: 12px/1.65 Consolas, monospace; }
.response-list div { margin: 0; padding: 8px 0; border-bottom: 1px solid var(--line); }
.response-list dt { font-family: Consolas, monospace; }
.assertions { list-style: none; padding: 0; margin: 0; }
.assertions li { display: grid; gap: 4px; padding: 9px 0; border-bottom: 1px solid var(--line); overflow-wrap: anywhere; }
[data-pass="true"] { color: var(--teal, #20745b); }
</style>
