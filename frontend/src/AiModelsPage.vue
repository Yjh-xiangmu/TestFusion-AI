<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { BrainCircuit, KeyRound } from '@lucide/vue'
import StatusMessage from './shared/StatusMessage.vue'
import { account, ApiError, describeError, request } from './shared/session'

type Provider = 'openai' | 'deepseek'
type CheckStatus = 'available' | 'model_missing' | 'unauthorized' | 'rate_limited' | 'provider_error' | 'network_error'

interface ModelConfig {
  id: number
  name: string
  provider: Provider
  model_id: string
  has_key: boolean
  last_checked_at: string | null
  last_check_status: CheckStatus | null
}

interface ConnectionCheck {
  status: CheckStatus
  message: string
  checked_at: string
}

const providers = { openai: 'OpenAI', deepseek: 'DeepSeek' } as const
const exampleIds = { openai: '例如 gpt-4o-mini', deepseek: '例如 deepseek-chat' } as const
const checkLabels: Record<CheckStatus, string> = {
  available: '模型可用', model_missing: '列表中未找到模型', unauthorized: '密钥或权限被拒绝',
  rate_limited: '提供商限流', provider_error: '提供商响应异常', network_error: '连接失败',
}
const basePath = '/ai/model-configs'
const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const models = ref<ModelConfig[]>([])
const loading = ref(true)
const listError = ref('')
const formError = ref('')
const actionError = ref('')
const notice = ref('')
const active = ref<string | null>(null)
const editingId = ref<number | null>(null)
const deleteTarget = ref<ModelConfig | null>(null)
const name = ref('')
const provider = ref<Provider>('openai')
const modelId = ref('')
const apiKey = ref('')

async function loadModels() {
  loading.value = true
  listError.value = ''
  try {
    models.value = await request<ModelConfig[]>(basePath)
  } catch (error) {
    listError.value = describeError(error)
  } finally {
    loading.value = false
  }
}

function csrfHeaders() {
  const csrfToken = account.value?.csrf_token
  if (!csrfToken) throw new ApiError(401, '登录状态已失效，请重新登录。')
  return { 'X-CSRF-Token': csrfToken }
}

function clearMessages() {
  formError.value = ''
  actionError.value = ''
  notice.value = ''
}

function clearEditor() {
  editingId.value = null
  name.value = ''
  provider.value = 'openai'
  modelId.value = ''
  apiKey.value = ''
  formError.value = ''
}

function edit(config: ModelConfig) {
  clearMessages()
  editingId.value = config.id
  name.value = config.name
  provider.value = config.provider
  modelId.value = config.model_id
  apiKey.value = ''
}

async function save() {
  if (active.value) return
  clearMessages()
  const savedId = editingId.value
  const details = { name: name.value, model_id: modelId.value }
  const key = apiKey.value.trim()
  if (savedId === null && !key) {
    formError.value = '请填写提供商 API 密钥。'
    return
  }
  const data = savedId === null ? { ...details, provider: provider.value, api_key: key }
    : { ...details, ...(key ? { api_key: key } : {}) }
  active.value = 'save'
  try {
    const saved = await request<ModelConfig>(savedId === null ? basePath : `${basePath}/${savedId}`, {
      method: savedId === null ? 'POST' : 'PATCH', headers: csrfHeaders(), body: JSON.stringify(data),
    })
    models.value = savedId === null ? [saved, ...models.value] : models.value.map(item => item.id === savedId ? saved : item)
    clearEditor()
    notice.value = '模型配置已保存。'
  } catch (error) {
    formError.value = describeError(error)
  } finally {
    apiKey.value = ''
    active.value = null
  }
}

async function verify(config: ModelConfig) {
  if (active.value) return
  clearMessages()
  active.value = `verify-${config.id}`
  try {
    const check = await request<ConnectionCheck>(`${basePath}/${config.id}/verify`, { method: 'POST', headers: csrfHeaders() })
    models.value = models.value.map(item => item.id === config.id
      ? { ...item, last_check_status: check.status, last_checked_at: check.checked_at } : item)
    if (check.status === 'available') notice.value = check.message
    else actionError.value = check.message
  } catch (error) {
    actionError.value = describeError(error)
  } finally {
    active.value = null
  }
}

async function remove() {
  const config = deleteTarget.value
  if (!config || active.value) return
  clearMessages()
  active.value = 'delete'
  try {
    await request<void>(`${basePath}/${config.id}`, { method: 'DELETE', headers: csrfHeaders() })
    models.value = models.value.filter(item => item.id !== config.id)
    if (editingId.value === config.id) clearEditor()
    deleteTarget.value = null
    notice.value = '模型配置已删除。'
  } catch (error) {
    actionError.value = describeError(error)
  } finally {
    active.value = null
  }
}

onMounted(loadModels)
</script>

<template>
  <div class="page-heading">
    <div>
      <h1>AI 模型配置</h1>
      <p>保存个人模型和密钥，按需验证连接与模型权限。</p>
    </div>
  </div>

  <div class="model-layout">
    <section class="surface model-list" aria-labelledby="model-list-title" :aria-busy="loading">
      <h2 id="model-list-title"><BrainCircuit :size="19" aria-hidden="true" /> 我的模型</h2>
      <StatusMessage :message="actionError" />
      <StatusMessage :message="notice" tone="success" />
      <p v-if="loading" role="status">正在加载配置…</p>
      <div v-else-if="listError" class="model-list-state">
        <StatusMessage :message="listError" />
        <button type="button" class="button secondary" @click="loadModels">重试</button>
      </div>
      <p v-else-if="models.length === 0" class="model-list-state">暂无模型配置。填写表单即可添加。</p>
      <ul v-else class="model-rows">
        <li v-for="config in models" :key="config.id" class="model-row">
          <div class="model-summary">
            <h3>{{ config.name }}</h3>
            <p>{{ providers[config.provider] }} · <code>{{ config.model_id }}</code></p>
            <p class="model-meta">
              <KeyRound :size="14" aria-hidden="true" /> {{ config.has_key ? '密钥已加密保存' : '未填写密钥' }}
              <span v-if="config.last_check_status"> · {{ checkLabels[config.last_check_status] }}</span>
              <span v-else> · 待验证</span>
              <time v-if="config.last_checked_at" :datetime="config.last_checked_at"> · {{ dateFormat.format(new Date(config.last_checked_at)) }}</time>
            </p>
          </div>
          <div class="model-actions">
            <button type="button" class="button secondary" :disabled="active !== null" @click="verify(config)">
              {{ active === `verify-${config.id}` ? '正在验证…' : '验证连接' }}
            </button>
            <button type="button" class="button secondary" :disabled="active !== null" @click="edit(config)">编辑</button>
            <button type="button" class="button secondary" :disabled="active !== null" @click="deleteTarget = config">删除</button>
          </div>
          <div v-if="deleteTarget?.id === config.id" class="model-confirm" role="group" aria-label="删除模型确认">
            <p>删除「{{ config.name }}」及其已保存的密钥？</p>
            <button type="button" class="button secondary" :disabled="active !== null" @click="deleteTarget = null">取消</button>
            <button type="button" class="button primary" :disabled="active !== null" @click="remove">
              {{ active === 'delete' ? '正在删除…' : '确认删除' }}
            </button>
          </div>
        </li>
      </ul>
    </section>

    <section class="surface model-editor" aria-labelledby="model-editor-title">
      <h2 id="model-editor-title">{{ editingId === null ? '新增模型' : '编辑模型' }}</h2>
      <StatusMessage :message="formError" />
      <form class="model-form" @submit.prevent="save">
        <div class="field">
          <label for="ai-model-name">显示名称</label>
          <input id="ai-model-name" v-model.trim="name" type="text" maxlength="80" required :disabled="active !== null" placeholder="例如 日常测试助手">
        </div>
        <div class="field">
          <label for="ai-model-provider">提供商</label>
          <select id="ai-model-provider" v-model="provider" :disabled="editingId !== null || active !== null">
            <option v-for="(label, value) in providers" :key="value" :value="value">{{ label }}</option>
          </select>
        </div>
        <div class="field">
          <label for="ai-model-id">模型标识</label>
          <input id="ai-model-id" v-model.trim="modelId" type="text" maxlength="160" required :disabled="active !== null" :placeholder="exampleIds[provider]">
        </div>
        <div class="field">
          <label for="ai-model-key">API 密钥</label>
          <input id="ai-model-key" v-model="apiKey" type="password" autocomplete="new-password" maxlength="512"
            :required="editingId === null" :disabled="active !== null" :placeholder="editingId === null ? '输入提供商签发的密钥' : '留空保留当前密钥'">
        </div>
        <div class="model-actions">
          <button type="submit" class="button primary" :disabled="active !== null">{{ active === 'save' ? '正在保存…' : '保存配置' }}</button>
          <button v-if="editingId !== null" type="button" class="button secondary" :disabled="active !== null" @click="clearEditor">取消编辑</button>
        </div>
      </form>
    </section>
  </div>
</template>

<style scoped>
.model-layout { display: grid; grid-template-columns: minmax(0, 1.65fr) minmax(270px, 1fr); gap: 16px; align-items: start; }
.model-list, .model-editor { display: grid; gap: 14px; padding: 18px; min-width: 0; }
h2 { display: flex; align-items: center; gap: 8px; font-size: 16px; margin: 0; }
h3 { font-size: 15px; margin: 0 0 5px; }
p { margin: 0; line-height: 1.55; }
.model-list-state { display: grid; gap: 10px; justify-items: start; color: var(--muted); }
.model-rows { display: grid; list-style: none; padding: 0; margin: 0; }
.model-row { padding: 13px 0; border-top: 1px solid var(--line); display: grid; gap: 9px; }
.model-summary { min-width: 0; overflow-wrap: anywhere; }
.model-meta { display: flex; gap: 3px; flex-wrap: wrap; align-items: center; color: var(--muted); font-size: 12px; }
.model-actions { display: flex; gap: 6px; flex-wrap: wrap; }
.model-confirm { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; border: 1px solid var(--line); border-radius: 8px; padding: 8px; }
.model-form { display: grid; gap: 13px; }
.model-form select { min-height: 38px; min-width: 0; padding: 7px 9px; border: 1px solid var(--line); background: var(--surface); color: var(--ink); border-radius: 8px; }
@media (max-width: 990px) { .model-layout { grid-template-columns: minmax(0, 1fr); } }
</style>
