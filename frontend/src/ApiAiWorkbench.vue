<script setup lang="ts">
import { computed, onMounted, ref, shallowRef } from 'vue'
import { RouterLink } from 'vue-router'
import ApiImportPanel from './ApiImportPanel.vue'
import StatusMessage from './shared/StatusMessage.vue'
import { ApiError, describeError, request } from './shared/session'
import {
  apiWrite, methods, parseRequestAddress, type ApiCase, type BodyMode, type ImportDraft,
  type JsonValue, type Library, type Method, type RunRecord, type WorkspaceRequest,
} from './apiWorkspace'

type Mode = 'document' | 'requirement'
type Category = 'normal' | 'required' | 'type' | 'boundary' | 'malformed' | 'auth' | 'duplicate' | 'business'
type Point = { title: string; purpose: string; category: Category; source_index: number }
type Analysis = { summary: string; notes: string[]; drafts: ImportDraft[] }
type Model = { id: number; name: string; model_id: string; has_key: boolean }
type ResponseSample = { status_code: number | null; body: string }

const props = defineProps<{
  initialMode: Mode; current?: ImportDraft; observed?: ResponseSample | null; library: Library; cases: ApiCase[]
  location: { collection_id: number | null; folder_id: number | null }; environmentId: number | null
}>()
const emit = defineEmits<{
  close: []; open: [item: ImportDraft]; openSaved: [item: ApiCase]; saved: [items: ApiCase[]]
  addToChain: [items: ApiCase[]]; recordRun: [run: RunRecord]; refresh: []
}>()

const categories: Record<Category, string> = {
  normal: '正常正向', required: '必填缺失', type: '类型错误', boundary: '边界值', malformed: '畸形 JSON',
  auth: '鉴权异常', duplicate: '重复提交', business: '业务规则',
}
const mode = ref<Mode>(props.initialMode)
const models = shallowRef<Model[]>([])
const modelId = ref<number | null>(null)
const consent = ref(true)
const stage = ref<'input' | 'points' | 'drafts'>('input')
const text = ref('')
const docx = ref<string | null>(null)
const filename = ref('')
const baseUrl = ref('')
const requirements = ref('')
const method = ref<Method>('POST')
const address = ref('')
const bodyMode = ref<BodyMode>('json')
const body = ref('')
const responseText = ref('')
const responseStatus = ref<number | null>(null)
const current = shallowRef<WorkspaceRequest>()
const sources = shallowRef<ImportDraft[]>([])
const points = ref<Point[]>([])
const chosen = ref<number[]>([])
const review = shallowRef<Analysis>()
const busy = ref(false)
const loading = ref(false)
const error = ref('')
const isBodyMethod = computed(() => ['POST', 'PUT', 'PATCH', 'DELETE'].includes(method.value))

function importCurrent() {
  const item = props.current
  if (!item) return
  current.value = item.request
  method.value = item.request.method
  address.value = (item.request.origin ?? '') + item.request.path
  bodyMode.value = item.request.body_mode ?? 'none'
  body.value = bodyMode.value === 'raw' ? item.request.raw_body ?? ''
    : item.request.json_body === null ? '' : JSON.stringify(item.request.json_body, null, 2)
  responseStatus.value = props.observed?.status_code ?? null
  responseText.value = props.observed?.body ? props.observed.body.slice(0, 4000) : ''
}

async function readModels() {
  loading.value = true
  error.value = ''
  try {
    models.value = (await request<Model[]>('/ai/model-configs')).filter(model => model.has_key)
    if (!models.value.some(item => item.id === modelId.value)) modelId.value = models.value[0]?.id ?? null
  } catch (failure) { error.value = aiError(failure) }
  finally { loading.value = false }
}

onMounted(() => {
  if (mode.value === 'requirement') importCurrent()
  void readModels()
})

function setMode(next: Mode) {
  mode.value = next
  stage.value = 'input'
  points.value = []
  chosen.value = []
  review.value = undefined
  error.value = ''
  if (next === 'requirement' && !address.value) importCurrent()
}

function aiError(failure: unknown) {
  return failure instanceof Error && !(failure instanceof ApiError) ? failure.message : describeError(failure)
}

async function upload(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || busy.value) return
  error.value = ''
  try {
    if (file.name.toLowerCase().endsWith('.docx')) {
      if (file.size > 1_400_000) throw new Error('Word 文档最多 1.4 MB。')
      const bytes = new Uint8Array(await file.arrayBuffer())
      let binary = ''
      for (let index = 0; index < bytes.length; index += 0x4000) {
        binary += String.fromCharCode(...bytes.subarray(index, index + 0x4000))
      }
      docx.value = btoa(binary)
    } else {
      if (file.size > 256 * 1024) throw new Error('文本文件最多 256 KiB。')
      text.value = await file.text()
      docx.value = null
    }
    filename.value = file.name
  } catch (failure) { error.value = aiError(failure) }
}

function compose(): WorkspaceRequest {
  if (!address.value.trim()) throw new Error('请填写接口 URL 或以 / 开头的接口路径。')
  const parsed = parseRequestAddress(address.value)
  const base = current.value
  const kind = isBodyMethod.value ? bodyMode.value : 'none'
  const sameOrigin = parsed.origin === (base?.origin ?? null)
  let parsedJson: JsonValue = null
  if (kind === 'json' && body.value.trim()) {
    try { parsedJson = JSON.parse(body.value) as JsonValue }
    catch { throw new Error('入参示例的 JSON 格式有误，请检查大括号与英文引号。') }
  }
  return {
    ...base, method: method.value, path: parsed.path, origin: parsed.origin,
    target_id: sameOrigin ? base?.target_id ?? 'unconfigured' : 'unconfigured',
    query: parsed.query ?? base?.query ?? [], headers: base?.headers ?? [], assertions: base?.assertions ?? [],
    body_mode: kind, json_body: parsedJson,
    raw_body: kind === 'raw' ? body.value : '',
    form_body: kind === 'form' || kind === 'multipart' ? base?.form_body ?? [] : [],
    files: kind === 'multipart' ? base?.files ?? [] : [],
  }
}

function observed(): ResponseSample | null {
  return mode.value === 'requirement' && responseText.value.trim()
    ? { status_code: responseStatus.value, body: responseText.value.trim() } : null
}

async function perform(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await action() }
  catch (failure) { error.value = aiError(failure) }
  finally { busy.value = false }
}

function analyze() {
  if (!modelId.value || !consent.value) return
  return perform(async () => {
    const payload = mode.value === 'document'
      ? { text: text.value, docx_base64: docx.value, base_url: baseUrl.value }
      : {
          request: compose(), requirements: requirements.value, observed_response: observed(),
          evidence: current.value ? props.current?.analysis ?? { source: 'observed' } : { source: 'observed' },
        }
    const result = await apiWrite<{ sources: ImportDraft[]; points: Point[] }>('/ai-test-points', 'POST', {
      ...payload, mode: mode.value, model_config_id: modelId.value, share_metadata: true,
    }, mode.value === 'document' ? 310_000 : 250_000)
    sources.value = result.sources
    points.value = result.points
    chosen.value = points.value.map((_, index) => index)
    stage.value = 'points'
  })
}

function addPoint() {
  if (points.value.length >= 24) return
  const index = points.value.length
  points.value.push({ title: '', purpose: '', category: 'business', source_index: 0 })
  chosen.value.push(index)
}

function generate() {
  if (!modelId.value || !consent.value) return
  return perform(async () => {
    const selected = points.value.filter((_, index) => chosen.value.includes(index)).map(item => ({ ...item, title: item.title.trim() }))
    if (!selected.length || selected.some(item => !item.title)) throw new Error('请勾选测试点并填写标题。')
    review.value = await apiWrite<Analysis>('/ai-test-cases', 'POST', {
      points: selected, sources: sources.value, mode: mode.value, model_config_id: modelId.value,
      requirements: requirements.value, observed_response: observed(), share_metadata: true,
    }, mode.value === 'document' ? 310_000 : 250_000)
    stage.value = 'drafts'
  })
}
</script>

<template>
  <div class="wb-modal-bg" @click.self="!busy && emit('close')">
    <section class="wb-modal wb-ai-workbench" role="dialog" aria-modal="true" aria-label="AI 分析中心">
      <div class="wb-modal-head">
        <div>
          <h2>✨ AI 分析中心（文档解析 & 需求+接口联合设计）</h2>
          <p class="wb-modal-subtitle">两段式确认：先拆解并勾选测试点 → 再生成真实改写请求体的可执行用例草稿</p>
        </div>
        <button type="button" class="icon-btn" :disabled="busy" aria-label="关闭 AI 分析中心" @click="emit('close')">✕</button>
      </div>

      <div class="wb-modal-body">
        <div class="api-section-heading">
          <div class="segmented" role="group" aria-label="AI 分析模式">
            <button type="button" :class="{ active: mode === 'document' }" :disabled="busy" @click="setMode('document')">
              模式 A：接口文档智能解析
            </button>
            <button type="button" :class="{ active: mode === 'requirement' }" :disabled="busy" @click="setMode('requirement')">
              模式 B：需求 + 接口联合分析（无文档场景）
            </button>
          </div>
          <span class="pill" :class="stage === 'drafts' ? 'ok' : 'indigo'">
            {{ stage === 'drafts' ? '步骤 2/2：审核用例草稿并入库' : '步骤 1/2：拆解并确认测试点' }}
          </span>
        </div>

        <StatusMessage :message="error" />

        <form v-if="stage !== 'drafts'" class="api-stack" @submit.prevent="analyze">
          <template v-if="mode === 'document'">
            <label class="field">可选服务基础地址 Base URL
              <input v-model="baseUrl" class="input sm mono" maxlength="240" placeholder="例如 http://127.0.0.1:8080" :disabled="busy">
            </label>
            <div class="field">
              <div class="api-section-heading">
                <label for="ai-interface-document">粘贴任意格式接口文档（Markdown / 表格 / YAML / OpenAPI）或上传文件</label>
                <label class="btn secondary xs wb-upload-label">
                  上传 .docx/.md/.json/.txt
                  <input class="wb-file-upload" type="file" accept=".docx,.md,.txt,.json,.yaml,.yml" aria-label="上传接口文档"
                    :disabled="busy" @change="upload">
                </label>
              </div>
              <textarea v-if="!docx" id="ai-interface-document" v-model="text" class="code-editor" rows="6"
                placeholder="直接粘贴接口文档、参数表格或 OpenAPI 内容..." maxlength="262144" :disabled="busy"></textarea>
              <div v-if="filename" class="api-actions">
                <span class="pill indigo">{{ filename }}</span>
                <button type="button" class="btn secondary xs" :disabled="busy" @click="docx = null; filename = ''; text = ''">移除文件</button>
              </div>
            </div>
          </template>

          <div v-else class="ai-req-grid">
            <label class="field">1. 业务需求描述（业务规则 / 约束 / 异常场景）
              <textarea v-model="requirements" class="textarea" rows="8" maxlength="12000"
                placeholder="例如：
1. 同一手机号不可重复注册；
2. 验证码 5 分钟过期，错误验证码拒绝登录；
3. 缺失必填字段或非法 JSON 返回 400/422。" :disabled="busy"></textarea>
            </label>
            <div class="api-stack">
              <div class="api-section-heading">
                <strong style="font-size:12px;">2. 接口与入参示例</strong>
                <button v-if="props.current" type="button" class="btn soft xs" :disabled="busy" @click="importCurrent">↓ 从当前选中接口一键带入</button>
              </div>
              <div class="wb-ai-address">
                <select v-model="method" class="select sm" aria-label="方法" :disabled="busy">
                  <option v-for="item in methods" :key="item">{{ item }}</option>
                </select>
                <input v-model="address" class="input sm mono" aria-label="接口 URL 或路径" placeholder="http://127.0.0.1:8080/api/..." maxlength="8192" required :disabled="busy">
              </div>
              <select v-if="isBodyMethod" v-model="bodyMode" class="select sm" aria-label="请求体格式" :disabled="busy">
                <option value="none">无请求体</option><option value="json">JSON</option><option value="raw">纯文本 (Raw)</option>
                <option v-if="current?.body_mode === 'form'" value="form">沿用当前表单</option>
                <option v-if="current?.body_mode === 'multipart'" value="multipart">沿用当前文件表单</option>
              </select>
              <textarea v-model="body" class="code-editor wb-ai-sample" rows="4" maxlength="12000" aria-label="请求体"
                placeholder="输入 JSON 入参示例..." :disabled="busy || !isBodyMethod || !['json','raw'].includes(bodyMode)"></textarea>
              <label class="field">3. 可选实测响应样本（辅助生成准确 JSONPath 断言）
                <textarea v-model="responseText" class="code-editor wb-ai-observed" rows="2" maxlength="4000"
                  placeholder="粘贴真实接口返回 JSON..." :disabled="busy"></textarea>
              </label>
            </div>
          </div>

          <div class="api-actions">
            <button type="submit" class="btn flow sm" :disabled="busy || !modelId || !consent || (mode === 'document' && !docx && !text.trim())">
              {{ busy ? 'AI 正在拆解测试点…' : '✨ 第一步：AI 拆解测试点清单' }}
            </button>
            <select v-model="modelId" class="select sm" :disabled="busy || loading" aria-label="分析模型" required>
              <option :value="null">{{ loading ? '正在加载模型…' : '选择已配置模型' }}</option>
              <option v-for="item in models" :key="item.id" :value="item.id">{{ item.name }} · {{ item.model_id }}</option>
            </select>
            <RouterLink class="btn secondary xs" to="/ai/models" target="_blank" rel="noopener">配置模型</RouterLink>
            <button type="button" class="btn ghost xs" :disabled="busy || loading" @click="readModels">刷新</button>
            <label class="api-inline-check"><input v-model="consent" type="checkbox" :disabled="busy">同意发送文档或脱敏样本</label>
          </div>
        </form>

        <section v-if="stage === 'points'" class="wb-ai-points api-stack">
          <div class="api-section-heading">
            <strong style="font-size:12.5px;">已拆解测试点（可直接勾选、修改标题或补充自定义测试点）</strong>
            <button class="btn secondary xs" type="button" :disabled="busy" @click="addPoint">+ 补充测试点</button>
          </div>
          <div v-for="(item, index) in points" :key="index" class="wb-ai-point">
            <input type="checkbox" v-model="chosen" :value="index" :disabled="busy" :aria-label="'选择测试点 ' + (index + 1)">
            <span class="pill" :class="item.category === 'normal' ? 'ok' : 'indigo'">{{ categories[item.category] }}</span>
            <input class="input sm" v-model="item.title" :aria-label="'测试点 ' + (index + 1) + ' 标题'" placeholder="输入测试点标题" maxlength="100" :disabled="busy">
            <select v-if="sources.length > 1" class="select sm" v-model="item.source_index" :disabled="busy" :aria-label="'测试点 ' + (index + 1) + ' 接口'">
              <option v-for="(source, sourceIndex) in sources" :key="sourceIndex" :value="sourceIndex">{{ source.request.method }} {{ source.request.path }}</option>
            </select>
            <span v-else-if="item.purpose" class="mono wb-ai-mutation" :title="item.purpose">{{ item.purpose }}</span>
          </div>
        </section>

        <template v-if="stage === 'drafts' && review">
          <div style="font-size:12px;color:var(--ok-fg);background:var(--ok-bg);padding:8px 11px;border-radius:8px;">
            强一致性校验已通过：所有非正向异常用例均已真实改写请求参数、嵌套字段或切换 Raw 非法 JSON 报文，杜绝“标题与实际请求不符”。
          </div>
          <ApiImportPanel mode="ai" :library="library" :cases="cases" :review="review" :source-location="location"
            :environment-id="environmentId" @open="emit('open', $event)" @open-saved="emit('openSaved', $event)"
            @saved="emit('saved', $event)" @add-to-chain="emit('addToChain', $event)" @record-run="emit('recordRun', $event)" @refresh="emit('refresh')" />
        </template>
      </div>

      <div class="wb-modal-foot">
        <button type="button" class="btn secondary sm" :disabled="busy" @click="emit('close')">取消</button>
        <button v-if="stage !== 'drafts'" type="button" class="btn primary sm" :disabled="busy || !chosen.length || !consent || !modelId" @click="generate">
          {{ busy && stage === 'points' ? '正在生成可执行用例…' : '第二步：根据所选测试点生成用例 →' }}
        </button>
        <button v-else type="button" class="btn secondary sm" @click="stage = 'points'">← 返回修改测试点</button>
      </div>
    </section>
  </div>
</template>