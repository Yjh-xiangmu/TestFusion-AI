<script setup lang="ts">
import { computed, onMounted, ref, shallowRef } from 'vue'
import { Sparkles, X } from '@lucide/vue'
import { RouterLink } from 'vue-router'
import StatusMessage from './shared/StatusMessage.vue'
import { describeError, request } from './shared/session'
import { apiWrite, projectDatabasePath, projectDatabaseWaitMs, sqlRelationshipLabel, type ProjectSqlDraft } from './apiWorkspace'

type Model = { id: number; name: string; model_id: string; has_key: boolean }
const props = defineProps<{ projectId: number; databaseId: number; databaseName: string; focusedTable?: string; running: boolean }>()
const emit = defineEmits<{ close: []; fill: [sql: string]; run: [sql: string] }>()
const models = shallowRef<Model[]>([])
const modelId = ref<number>()
const modelsLoading = ref(false)
const loading = ref(false)
const prompt = ref('')
const draft = shallowRef<ProjectSqlDraft>()
const error = ref('')
const examples = computed(() => {
  const table = props.focusedTable
  return [
    { label: '查看前 20 行', text: table ? '查看 ' + table + ' 的前 20 行数据' : '选择当前库中最合适的业务表，查看前 20 行数据' },
    { label: '统计记录数量', text: table ? '统计 ' + table + ' 的记录总数' : '统计当前库主要业务表的记录总数' },
  ]
})

async function loadModels() {
  modelsLoading.value = true
  error.value = ''
  try {
    models.value = (await request<Model[]>('/ai/model-configs')).filter(item => item.has_key)
    modelId.value = models.value[0]?.id
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    modelsLoading.value = false
  }
}

async function generate() {
  const description = prompt.value.trim()
  if (modelId.value === undefined || !description || loading.value) return
  loading.value = true
  error.value = ''
  draft.value = undefined
  try {
    draft.value = await apiWrite<ProjectSqlDraft>(projectDatabasePath(props.projectId, props.databaseId) + '/ai-sql', 'POST', {
      model_config_id: modelId.value, description, table: props.focusedTable,
    }, projectDatabaseWaitMs.ai)
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    loading.value = false
  }
}

onMounted(() => { void loadModels() })
</script>

<template>
  <aside class="wb-sql-ai" aria-label="AI 生成 SQL">
    <div class="wb-sql-ai-title">
      <Sparkles :size="16" /><strong>AI 生成 SQL</strong>
      <button class="icon-btn xs" type="button" aria-label="关闭 AI 面板" @click="emit('close')"><X :size="15" /></button>
    </div>
    <div class="wb-sql-ai-body">
      <span class="wb-sql-schema-label">{{ databaseName }}{{ focusedTable ? ' · ' + focusedTable : '' }}</span>
      <p v-if="modelsLoading" class="wb-sql-muted" role="status">正在读取可用模型…</p>
      <div v-else-if="!models.length && !error" class="wb-sql-muted">
        <RouterLink to="/ai/models" class="btn secondary sm">配置 AI 模型</RouterLink>
      </div>
      <form v-if="models.length" class="api-stack" @submit.prevent="generate">
        <label class="field">模型
          <select v-model="modelId" class="select sm" :disabled="loading">
            <option v-for="model in models" :key="model.id" :value="model.id">{{ model.name }} · {{ model.model_id }}</option>
          </select>
        </label>
        <label class="field">描述你要做什么
          <textarea v-model="prompt" class="textarea" rows="4" maxlength="2400" :disabled="loading"
            placeholder="例如 · 查询最近 7 天各订单状态的数量"></textarea>
        </label>
        <div class="api-actions">
          <button v-for="example in examples" :key="example.label" type="button" class="btn secondary xs"
            :disabled="loading" @click="prompt = example.text">{{ example.label }}</button>
        </div>
        <button class="btn flow sm api-fit" type="submit" :disabled="loading || !prompt.trim() || modelId === undefined">
          <Sparkles :size="13" />{{ loading ? '正在生成…' : '生成 SQL' }}
        </button>
        <p class="wb-sql-muted">结合当前库的表结构、注释和知识库生成。</p>
      </form>
      <StatusMessage :message="error" />
      <button v-if="error && !models.length" class="btn secondary sm api-fit" type="button" @click="loadModels">重试读取模型</button>
      <section v-if="draft" class="wb-sql-ai-draft" aria-label="生成的 SQL 草稿">
        <p v-if="draft.summary">{{ draft.summary }}</p>
        <textarea class="textarea mono" rows="7" aria-label="生成的 SQL" :value="draft.sql" readonly></textarea>
        <details v-if="draft.context" class="wb-sql-ai-context">
          <summary>本次参考结构 · {{ draft.context.tables.length }} 张表、{{ draft.context.relations.length }} 条关系</summary>
          <p class="mono">{{ draft.context.tables.join('、') }}</p>
          <ul v-if="draft.context.relations.length">
            <li v-for="(relation, index) in draft.context.relations" :key="index">
              <code>{{ sqlRelationshipLabel(relation) }}</code>
              <span>{{ relation.source === 'manual' ? '知识库' : '数据库外键' }}</span>
              <p v-if="relation.description" class="wb-sql-muted">{{ relation.description }}</p>
            </li>
          </ul>
          <p v-if="draft.context.limited" class="wb-sql-muted">
            <template v-if="draft.context.total_tables !== undefined">
              本次参考 {{ draft.context.tables.length }} / {{ draft.context.total_tables }} 张可见表。
            </template>
            结构较多，已优先保留相关表和连接字段。描述中写明表名或字段名可以提高它们的优先级。
          </p>
        </details>
        <div class="api-actions">
          <button class="btn primary sm" type="button" @click="emit('fill', draft.sql)">填入编辑器</button>
          <button class="btn secondary sm" type="button" :disabled="running" @click="emit('run', draft.sql)">运行草稿</button>
        </div>
      </section>
    </div>
  </aside>
</template>
