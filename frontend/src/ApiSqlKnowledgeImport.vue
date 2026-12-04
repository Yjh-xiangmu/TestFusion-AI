<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { Sparkles } from '@lucide/vue'
import { RouterLink } from 'vue-router'
import { apiWrite, projectDatabaseWaitMs, sqlRelationshipLabel } from './apiWorkspace'
import { mergeTableNotes, sqlRelationIdentity, type SqlKnowledgeContent, type SqlKnowledgeImportPreview } from './apiSqlKnowledgeImport'
import { ApiError, describeError, request } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'

type Model = { id: number; name: string; model_id: string; has_key: boolean }

const props = defineProps<{ path: string; scopeKey: string; disabled: boolean }>()
const emit = defineEmits<{ apply: [content: SqlKnowledgeContent] }>()
const models = shallowRef<Model[]>([])
const modelId = ref<number>()
const file = shallowRef<File>()
const sections = shallowRef<string[]>([])
const previews = shallowRef<SqlKnowledgeImportPreview[]>([])
const excludedTables = ref<string[]>([])
const excludedRelations = ref<string[]>([])
const search = ref('')
const busy = ref(false)
const loadingModels = ref(false)
const modelError = ref('')
const error = ref('')
let alive = true

const tables = computed(() => mergeTableNotes([], previews.value.flatMap(preview => preview.table_notes)))
const relations = computed(() => {
  const byMapping = new Map<string, SqlKnowledgeImportPreview['relations'][number]>()
  for (const preview of previews.value) {
    for (const relation of preview.relations) {
      const key = sqlRelationIdentity(relation)
      if (!byMapping.has(key)) byMapping.set(key, relation)
    }
  }
  return [...byMapping.entries()]
})
const unmatched = computed(() => [...new Set(previews.value.flatMap(preview => preview.unmatched))])
const term = computed(() => search.value.trim().toLowerCase())
const visibleTables = computed(() => tables.value.filter(table =>
  [table.name, ...table.aliases].some(value => value.toLowerCase().includes(term.value))))
const visibleRelations = computed(() => relations.value.filter(([, relation]) =>
  sqlRelationshipLabel(relation).toLowerCase().includes(term.value)))
const canAnalyze = computed(() => !!file.value && !!modelId.value && !busy.value && !props.disabled &&
  (!sections.value.length || previews.value.length < sections.value.length))
const tableCount = computed(() => tables.value.length - excludedTables.value.length)
const relationCount = computed(() => relations.value.length - excludedRelations.value.length)
const cardinalities = { unknown: '', one_to_one: '一对一', one_to_many: '一对多', many_to_one: '多对一', many_to_many: '多对多' }

async function loadModels() {
  loadingModels.value = true
  modelError.value = ''
  try {
    models.value = (await request<Model[]>('/ai/model-configs')).filter(model => model.has_key)
    modelId.value = models.value[0]?.id
  } catch (cause) {
    modelError.value = describeError(cause)
  } finally {
    loadingModels.value = false
  }
}

function chooseFile(event: Event) {
  const next = (event.target as HTMLInputElement).files?.[0]
  if (!next || busy.value) return
  file.value = next
  error.value = ''
  sections.value = []
  previews.value = []
  excludedTables.value = []
  excludedRelations.value = []
  search.value = ''
}

async function readFile(selected: File) {
  const name = selected.name.toLowerCase()
  if (name.endsWith('.docx')) {
    if (selected.size > 1536 * 1024) throw new Error('Word 文档最多 1.5 MB，请按章节拆分后上传。')
    const docx_base64 = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader()
      reader.onerror = () => reject(new Error('无法打开 Word 文档，请重新选择文件。'))
      reader.onload = () => resolve(String(reader.result).split(',', 2)[1] ?? '')
      reader.readAsDataURL(selected)
    })
    return { docx_base64 }
  }
  if (!/\.(txt|md|markdown|csv)$/.test(name)) throw new Error('请选择 Word（.docx）、TXT、Markdown 或 CSV 文件。')
  if (selected.size > 1_200_004) throw new Error('文本文件过大，请按章节拆分后导入。')
  const bytes = new Uint8Array(await selected.arrayBuffer())
  const encoding = bytes[0] === 0xff && bytes[1] === 0xfe ? 'utf-16le'
    : bytes[0] === 0xfe && bytes[1] === 0xff ? 'utf-16be' : 'utf-8'
  let text: string
  try {
    text = new TextDecoder(encoding, { fatal: true }).decode(bytes)
  } catch {
    text = new TextDecoder('gb18030').decode(bytes)
  }
  return { text }
}

async function analyze() {
  const selected = file.value
  if (!canAnalyze.value || !selected || !modelId.value) return
  const model = modelId.value
  busy.value = true
  error.value = ''
  try {
    if (!sections.value.length) {
      const data = await readFile(selected)
      if (!alive) return
      const source = await apiWrite<{ sections: string[] }>(props.path + '/import/source', 'POST', {
        scope_key: props.scopeKey, ...data,
      }, projectDatabaseWaitMs.connection)
      sections.value = source.sections
    }
    while (alive && previews.value.length < sections.value.length) {
      const preview = await apiWrite<SqlKnowledgeImportPreview>(props.path + '/import/preview', 'POST', {
        scope_key: props.scopeKey, model_config_id: model, section: sections.value[previews.value.length],
      }, projectDatabaseWaitMs.ai)
      if (alive) previews.value = [...previews.value, preview]
    }
  } catch (cause) {
    if (cause instanceof ApiError && cause.code === 'API_AI_TIMEOUT') {
      error.value = describeError(new ApiError(cause.status, '当前段落分析超时。点击「继续分析」重试本段，已完成的草稿会保留。', cause.requestId, cause.code))
    } else {
      error.value = cause instanceof Error && !(cause instanceof ApiError) ? cause.message : describeError(cause)
    }
  } finally {
    busy.value = false
  }
}

function toggleExcluded(excluded: string[], value: string, event: Event) {
  const index = excluded.indexOf(value)
  if ((event.target as HTMLInputElement).checked) {
    if (index !== -1) excluded.splice(index, 1)
  } else if (index === -1) excluded.push(value)
}

function apply() {
  if (busy.value || props.disabled || (!tableCount.value && !relationCount.value)) return
  emit('apply', {
    table_notes: tables.value.filter(table => !excludedTables.value.includes(table.name)),
    relations: relations.value.filter(([key]) => !excludedRelations.value.includes(key)).map(([, relation]) => ({
      from_table: relation.from_table, to_table: relation.to_table, columns: relation.columns,
      cardinality: relation.cardinality, description: relation.description,
    })),
  })
}

onMounted(() => { void loadModels() })
onBeforeUnmount(() => { alive = false })
</script>

<template>
  <section class="api-stack wb-sql-knowledge-import" aria-label="AI 文档导入">
    <form class="api-stack wb-sql-knowledge-relation-editor" @submit.prevent="analyze">
      <div class="wb-sql-knowledge-pair">
        <label class="field">知识库文档
          <input class="input" type="file" aria-label="知识库文档" accept=".docx,.txt,.md,.markdown,.csv"
            :disabled="busy || disabled" @change="chooseFile">
          <small class="wb-sql-muted">支持 Word（.docx）、TXT、Markdown 和 CSV</small>
        </label>
        <label class="field">AI 模型
          <select v-model="modelId" class="select" aria-label="导入使用的 AI 模型" :disabled="busy || disabled || loadingModels || !models.length">
            <option v-if="!models.length" :value="undefined">{{ loadingModels ? '正在读取模型…' : '暂无可用模型' }}</option>
            <option v-for="model in models" :key="model.id" :value="model.id">{{ model.name }} · {{ model.model_id }}</option>
          </select>
        </label>
      </div>
      <StatusMessage :message="modelError" />
      <p class="wb-sql-muted">分析时，文档文字和相关数据库结构会发给所选模型。</p>
      <div class="api-actions">
        <button class="btn flow sm" type="submit" :disabled="!canAnalyze">
          <Sparkles :size="14" />{{ busy ? '分析中…' : previews.length < sections.length && sections.length ? '继续分析' : '提交给模型分析' }}
        </button>
        <button v-if="modelError" class="btn secondary sm" type="button" @click="loadModels">重试读取模型</button>
        <RouterLink v-else-if="!loadingModels && !models.length" class="btn secondary sm" to="/ai/models">配置 AI 模型</RouterLink>
        <span v-if="busy || sections.length" class="wb-sql-muted" role="status">
          <template v-if="!sections.length">正在读取文档…</template>
          <template v-else-if="busy">正在分析第 {{ previews.length + 1 }} / {{ sections.length }} 段（深度思考中，如单段偶发中断可点「继续分析」从当前段续传）</template>
          <template v-else>已分析 {{ previews.length }} / {{ sections.length }} 段</template>
        </span>
      </div>
    </form>

    <StatusMessage :message="error" />
    <template v-if="previews.length">
      <div class="api-section-heading wb-sql-knowledge-import-heading">
        <strong>草稿预览 · {{ tables.length }} 张表 · {{ relations.length }} 条关系</strong>
        <input v-if="tables.length || relations.length" v-model="search" class="input sm" aria-label="搜索导入草稿" placeholder="搜索表名、别名或关系">
        <button class="btn primary sm" type="button" :disabled="busy || disabled || (!tableCount && !relationCount)" @click="apply">
          填入所选草稿（{{ tableCount + relationCount }}）
        </button>
      </div>
      <p v-if="tables.length || relations.length" class="wb-sql-muted">批量补充空白说明和新关系。已有内容继续保留，填入后可编辑并保存。</p>
      <p v-if="!visibleTables.length && !visibleRelations.length" class="wb-sql-muted">
        {{ tables.length || relations.length ? '暂无符合搜索条件的草稿。' : '已分析的文档中暂无可填入的说明。' }}
      </p>
      <article v-for="table in visibleTables" :key="table.name" class="api-stack wb-sql-knowledge-import-item">
        <label class="wb-sql-knowledge-import-choice">
          <input type="checkbox" :aria-label="'采用表 ' + table.name" :checked="!excludedTables.includes(table.name)"
            :disabled="busy || disabled" @change="toggleExcluded(excludedTables, table.name, $event)">
          <code>{{ table.name }}</code><span v-if="table.aliases.length">{{ table.aliases.join('、') }}</span>
        </label>
        <p v-if="table.description">{{ table.description }}</p>
        <details v-if="table.fields.length">
          <summary>查看 {{ table.fields.length }} 个字段的说明</summary>
          <dl>
            <template v-for="field in table.fields" :key="field.name">
              <dt><code>{{ field.name }}</code></dt>
              <dd>{{ [field.description, field.unit && '单位 ' + field.unit, field.values].filter(Boolean).join(' · ') }}</dd>
            </template>
          </dl>
        </details>
      </article>
      <article v-for="[key, relation] in visibleRelations" :key="key" class="api-stack wb-sql-knowledge-import-item">
        <label class="wb-sql-knowledge-import-choice">
          <input type="checkbox" :aria-label="'采用关系 ' + sqlRelationshipLabel(relation)" :checked="!excludedRelations.includes(key)"
            :disabled="busy || disabled" @change="toggleExcluded(excludedRelations, key, $event)">
          <code>{{ sqlRelationshipLabel(relation) }}</code>
        </label>
        <p v-if="relation.description || cardinalities[relation.cardinality]">
          {{ [cardinalities[relation.cardinality], relation.description].filter(Boolean).join(' · ') }}
        </p>
        <p class="wb-sql-muted">{{ relation.source === 'foreign_key' ? '数据库外键 · ' : '' }}文档原文「{{ relation.evidence }}」</p>
      </article>
      <details v-if="unmatched.length" class="wb-sql-knowledge-import-item">
        <summary>待核对 · {{ unmatched.length }} 项</summary>
        <ul><li v-for="item in unmatched" :key="item">{{ item }}</li></ul>
      </details>
    </template>
  </section>
</template>
