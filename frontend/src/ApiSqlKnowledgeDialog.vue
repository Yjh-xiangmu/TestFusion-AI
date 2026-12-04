<script setup lang="ts">
import { computed, nextTick, onMounted, ref, shallowRef } from 'vue'
import { Plus, RefreshCw, Search, Sparkles, X } from '@lucide/vue'
import ApiSqlKnowledgeImport from './ApiSqlKnowledgeImport.vue'
import { useApiConfirmation } from './apiConfirmation'
import { mergeTableNotes, sqlRelationIdentity, type SqlKnowledgeContent } from './apiSqlKnowledgeImport'
import {
  apiRead, apiWrite, projectDatabasePath, projectDatabaseWaitMs, sqlRelationshipLabel,
  type Collection, type ProjectDatabase, type SqlFieldNote, type SqlForeignKey,
  type SqlKnowledgeCatalog, type SqlKnowledgeColumn, type SqlKnowledgeDocument, type SqlKnowledgeRelation,
  type SqlRelationCardinality, type SqlTableNote,
} from './apiWorkspace'
import { describeError } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'

type TableForm = Omit<SqlTableNote, 'aliases'> & { aliasesText: string }
type FieldProperty = 'description' | 'unit' | 'values'

const props = defineProps<{ project: Collection; connection: ProjectDatabase; initialTable?: string }>()
const emit = defineEmits<{ close: [] }>()
const confirm = useApiConfirmation()
const closeButton = ref<HTMLButtonElement>()
const contentBody = ref<HTMLElement>()
const page = ref<'tables' | 'relations' | 'import'>('tables')
const importVisited = ref(false)
const document = shallowRef<Pick<SqlKnowledgeDocument, 'scope_key' | 'revision'>>()
const catalog = shallowRef<SqlKnowledgeCatalog>()
const notes = ref<TableForm[]>([])
const relations = ref<SqlKnowledgeRelation[]>([])
const selectedTable = ref('')
const selectedRelation = ref<number>()
const tableSearch = ref('')
const fieldSearch = ref('')
const loading = ref(false)
const syncing = ref(false)
const saving = ref(false)
const loadError = ref('')
const syncError = ref('')
const saveError = ref('')
const notice = ref('')
const baseline = ref('')
const path = projectDatabasePath(props.project.id, props.connection.id) + '/knowledge'

const cardinalities: Record<SqlRelationCardinality, string> = {
  unknown: '未指定', one_to_one: '一对一', one_to_many: '一对多', many_to_one: '多对一', many_to_many: '多对多',
}
const schemaTables = computed(() => catalog.value?.tables ?? [])
const schemaByName = computed(() => new Map(schemaTables.value.map(table => [table.name, table])))
const names = computed(() => [...new Set([...schemaByName.value.keys(), ...notes.value.map(table => table.name)])]
  .sort((left, right) => left.localeCompare(right)))
const visibleTables = computed(() => {
  const term = tableSearch.value.trim().toLowerCase()
  const metadata = new Map(notes.value.map(note => [note.name, note.aliasesText]))
  return names.value.filter(name => (name + ' ' + (metadata.get(name) ?? '')).toLowerCase().includes(term))
})
const tableNotes = computed(() => notes.value.find(note => note.name === selectedTable.value))
const currentTable = computed(() => schemaByName.value.get(selectedTable.value))
const currentFields = computed(() => {
  const byName = new Map(currentTable.value?.columns.map(field => [field.name, field]))
  for (const field of tableNotes.value?.fields ?? []) {
    if (!byName.has(field.name)) byName.set(field.name, { name: field.name, type: '', nullable: true, key: '' })
  }
  const term = fieldSearch.value.trim().toLowerCase()
  return [...byName.values()].filter(field => field.name.toLowerCase().includes(term))
})
const fieldNotes = computed(() => new Map(tableNotes.value?.fields.map(field => [field.name, field])))
const editingRelation = computed(() => selectedRelation.value === undefined ? undefined : relations.value[selectedRelation.value])
const hasIncompleteRelation = computed(() => relations.value.some(relation => !completeRelation(relation)))
const dirty = computed(() => !!document.value && contentSignature() !== baseline.value)

function completeRelation(relation: SqlKnowledgeRelation) {
  return !!relation.from_table && !!relation.to_table && relation.columns.every(pair => pair.from_column && pair.to_column)
}

function currentContent() {
  return {
    table_notes: notes.value.map(note => ({
      name: note.name,
      description: note.description.trim(),
      aliases: [...new Set(note.aliasesText.split(/[,，、\n]+/).map(alias => alias.trim()).filter(Boolean))],
      fields: note.fields.map(field => ({
        name: field.name, description: field.description.trim(), unit: field.unit.trim(), values: field.values.trim(),
      })).filter(field => field.description || field.unit || field.values),
    })).filter(note => note.description || note.aliases.length || note.fields.length),
    relations: relations.value.map(relation => ({
      ...relation, description: relation.description.trim(), columns: relation.columns.map(pair => ({ ...pair })),
    })),
  }
}

function showImport() {
  importVisited.value = true
  page.value = 'import'
}

async function applyImport(draft: SqlKnowledgeContent) {
  if (!document.value || saving.value) return
  const previous = contentSignature()
  const current = currentContent()
  notes.value = mergeTableNotes(current.table_notes, draft.table_notes).map(note => ({
    name: note.name, description: note.description, aliasesText: note.aliases.join('、'), fields: note.fields,
  }))
  const existing = new Set(current.relations.map(sqlRelationIdentity))
  relations.value = [...current.relations, ...draft.relations.filter(relation => !existing.has(sqlRelationIdentity(relation)))]
  saveError.value = ''
  notice.value = previous === contentSignature() ? '所选草稿没有可补充的说明，已有内容已保留。'
    : '已填入所选草稿。核对后点击「保存知识库」。'
  if (draft.table_notes.length) {
    tableSearch.value = ''
    selectTable(draft.table_notes[0].name)
    page.value = 'tables'
  } else {
    page.value = 'relations'
  }
  await nextTick()
  if (contentBody.value) contentBody.value.scrollTop = 0
}

function contentSignature() {
  return JSON.stringify(currentContent())
}

function selectTable(name: string) {
  selectedTable.value = name
  fieldSearch.value = ''
  if (name && document.value && !notes.value.some(note => note.name === name)) {
    notes.value.push({ name, description: '', aliasesText: '', fields: [] })
  }
}

function chooseInitialTable() {
  const namesInView = names.value
  if (props.initialTable && namesInView.includes(props.initialTable)) selectTable(props.initialTable)
  else if (namesInView.includes(selectedTable.value)) selectTable(selectedTable.value)
  else selectTable(namesInView[0] ?? '')
}

function writeField(name: string, key: FieldProperty, event: Event) {
  const table = tableNotes.value
  if (!table) return
  const value = (event.target as HTMLInputElement | HTMLTextAreaElement).value
  const field = fieldNotes.value.get(name)
  if (field) field[key] = value
  else table.fields.push({ name, description: '', unit: '', values: '', [key]: value })
}

async function loadKnowledge() {
  loading.value = true
  loadError.value = ''
  try {
    const saved = await apiRead<SqlKnowledgeDocument>(path)
    document.value = { scope_key: saved.scope_key, revision: saved.revision }
    notes.value = saved.table_notes.map(note => ({
      name: note.name, description: note.description, aliasesText: note.aliases.join('、'), fields: note.fields,
    }))
    relations.value = saved.relations
    baseline.value = contentSignature()
    chooseInitialTable()
  } catch (cause) {
    loadError.value = describeError(cause)
  } finally {
    loading.value = false
  }
}

async function syncSchema() {
  if (syncing.value) return
  syncing.value = true
  syncError.value = ''
  try {
    const firstSync = !catalog.value
    catalog.value = await apiRead<SqlKnowledgeCatalog>(path + '/schema', projectDatabaseWaitMs.connection)
    if (!selectedTable.value || (firstSync && !dirty.value)) chooseInitialTable()
  } catch (cause) {
    syncError.value = describeError(cause)
  } finally {
    syncing.value = false
  }
}

function pickRelation(index: number) {
  page.value = 'relations'
  selectedRelation.value = index
}

function newRelation(from?: SqlForeignKey) {
  const pair = { from_column: '', to_column: '' }
  if (from) {
    const identity = sqlRelationIdentity(from)
    const saved = relations.value.findIndex(relation => sqlRelationIdentity(relation) === identity)
    if (saved >= 0) {
      pickRelation(saved)
      return
    }
  }
  relations.value.push({
    from_table: from?.from_table ?? (schemaByName.value.has(selectedTable.value) ? selectedTable.value : ''),
    to_table: from?.to_table ?? '',
    columns: from?.columns.map(item => ({ ...item })) ?? [pair],
    cardinality: 'unknown', description: '',
  })
  pickRelation(relations.value.length - 1)
}

function removeRelation(index: number) {
  relations.value.splice(index, 1)
  if (selectedRelation.value === index) selectedRelation.value = undefined
  else if (selectedRelation.value !== undefined && selectedRelation.value > index) selectedRelation.value--
}

function fieldsFor(table: string): SqlKnowledgeColumn[] {
  return schemaByName.value.get(table)?.columns ?? []
}

function relationAvailable(relation: SqlKnowledgeRelation) {
  return !catalog.value || relation.columns.every(pair =>
    fieldsFor(relation.from_table).some(field => field.name === pair.from_column) &&
    fieldsFor(relation.to_table).some(field => field.name === pair.to_column),
  )
}

async function save() {
  if (!document.value || saving.value || !dirty.value || hasIncompleteRelation.value) return
  saving.value = true
  saveError.value = ''
  notice.value = ''
  try {
    const next = await apiWrite<SqlKnowledgeDocument>(path, 'PUT', { ...document.value, ...currentContent() })
    document.value = { scope_key: next.scope_key, revision: next.revision }
    baseline.value = contentSignature()
    notice.value = '数据库知识库已保存。'
  } catch (cause) {
    saveError.value = describeError(cause)
  } finally {
    saving.value = false
  }
}

async function close() {
  if (saving.value) return
  if (dirty.value && !await confirm('本次编辑还没有保存。确定关闭知识库吗？', '关闭数据库知识库')) return
  emit('close')
}

onMounted(() => {
  closeButton.value?.focus()
  void loadKnowledge()
  void syncSchema()
})
</script>

<template>
  <div class="wb-modal-bg" @keydown.esc.stop="close">
    <section class="wb-modal wb-sql-knowledge-modal" role="dialog" aria-modal="true" aria-label="数据库知识库">
      <header class="wb-modal-head">
        <div>
          <h2>数据库知识库</h2>
          <p class="wb-modal-subtitle">{{ project.name }} / {{ connection.name }} · {{ connection.database_name }}</p>
        </div>
        <div class="api-actions">
          <button class="btn secondary sm" type="button" :disabled="syncing || saving" @click="syncSchema">
            <RefreshCw :size="14" />{{ syncing ? '同步中…' : '同步结构' }}
          </button>
          <button ref="closeButton" class="api-icon-sm" type="button" aria-label="关闭数据库知识库" :disabled="saving" @click="close">
            <X :size="16" />
          </button>
        </div>
      </header>
      <div ref="contentBody" class="wb-modal-body wb-sql-knowledge-body">
        <StatusMessage :message="loadError" />
        <StatusMessage :message="syncError" />
        <button v-if="loadError" class="btn secondary sm api-fit" type="button" :disabled="loading" @click="loadKnowledge">重试读取知识库</button>
        <p v-if="loading" class="wb-sql-muted" role="status">正在读取知识库…</p>
        <template v-if="document">
          <div class="wb-sql-knowledge-tabs">
            <div class="segmented" role="group" aria-label="知识库内容">
              <button type="button" :class="{ active: page === 'tables' }" :aria-pressed="page === 'tables'" @click="page = 'tables'">表与字段</button>
              <button type="button" :class="{ active: page === 'relations' }" :aria-pressed="page === 'relations'" @click="page = 'relations'">表关系</button>
              <button type="button" :class="{ active: page === 'import' }" :aria-pressed="page === 'import'" @click="showImport">
                <Sparkles :size="13" />AI 文档导入
              </button>
            </div>
            <span v-if="catalog" class="wb-sql-muted">{{ schemaTables.length }} 张表 · {{ catalog.foreign_keys.length }} 条外键</span>
          </div>

          <div v-if="page === 'tables'" class="wb-sql-knowledge-layout">
            <aside class="wb-sql-knowledge-sidebar api-stack" aria-label="知识库数据表">
              <label class="wb-sql-tree-search">
                <Search :size="14" /><input v-model="tableSearch" class="input sm" aria-label="搜索知识库数据表" placeholder="表名或别名">
              </label>
              <div class="wb-sql-table-tree">
                <button v-for="name in visibleTables" :key="name" class="wb-sql-table-node mono" type="button"
                  :title="name" :aria-pressed="name === selectedTable" @click="selectTable(name)"><span>{{ name }}</span></button>
              </div>
              <p v-if="!visibleTables.length" class="wb-sql-muted">{{ syncing ? '正在同步表结构…' : '暂无匹配的数据表。' }}</p>
            </aside>
            <div v-if="tableNotes" class="api-stack wb-sql-knowledge-detail">
              <h3 class="mono">{{ selectedTable }}</h3>
              <label class="field">表说明
                <textarea v-model="tableNotes.description" class="textarea" rows="2" maxlength="1000"
                  :disabled="saving" placeholder="这张表记录什么，常用于哪些业务查询"></textarea>
              </label>
              <p v-if="currentTable?.comment" class="wb-sql-muted">数据库注释 · {{ currentTable.comment }}</p>
              <label class="field">业务别名
                <input v-model="tableNotes.aliasesText" class="input" maxlength="500" :disabled="saving"
                  placeholder="例如 订单、交易单，用逗号或顿号分隔">
              </label>
              <div class="api-section-heading wb-sql-knowledge-field-list">
                <strong>字段说明</strong>
                <input v-model="fieldSearch" class="input sm" aria-label="搜索知识库字段" placeholder="搜索字段">
              </div>
              <details v-for="field in currentFields" :key="selectedTable + ':' + field.name" class="wb-sql-knowledge-field">
                <summary>
                  <span class="mono">{{ field.name }}</span>
                  <span class="wb-sql-muted">{{ field.type || '历史字段' }}</span>
                  <span v-if="fieldNotes.get(field.name)?.description || fieldNotes.get(field.name)?.unit || fieldNotes.get(field.name)?.values"
                    class="pill indigo">已补充</span>
                </summary>
                <div class="api-stack wb-sql-knowledge-detail">
                  <p v-if="field.comment" class="wb-sql-muted">数据库注释 · {{ field.comment }}</p>
                  <label class="field">字段说明
                    <textarea class="textarea" rows="2" maxlength="1000" :disabled="saving" :aria-label="'字段说明 ' + field.name"
                      :value="fieldNotes.get(field.name)?.description ?? ''" @input="writeField(field.name, 'description', $event)"></textarea>
                  </label>
                  <div class="wb-sql-knowledge-pair">
                    <label class="field">单位
                      <input class="input sm" maxlength="40" :disabled="saving" placeholder="如 分、秒"
                        :aria-label="'单位 ' + field.name" :value="fieldNotes.get(field.name)?.unit ?? ''" @input="writeField(field.name, 'unit', $event)">
                    </label>
                    <label class="field">枚举值或取值规则
                      <textarea class="textarea" rows="2" maxlength="1000" :disabled="saving" placeholder="如 2 = 已支付"
                        :aria-label="'取值规则 ' + field.name" :value="fieldNotes.get(field.name)?.values ?? ''" @input="writeField(field.name, 'values', $event)"></textarea>
                    </label>
                  </div>
                </div>
              </details>
              <p v-if="!currentFields.length" class="wb-sql-muted">暂无匹配的字段。</p>
            </div>
          </div>

          <div v-else-if="page === 'relations'" class="api-stack wb-sql-knowledge-relations">
            <div class="api-section-heading">
              <strong>业务关系</strong>
              <button class="btn secondary sm" type="button" :disabled="!schemaTables.length || saving" @click="newRelation()">
                <Plus :size="14" />新增关系
              </button>
            </div>
            <p v-if="!relations.length" class="wb-sql-muted">补充库里未声明的业务关联，或在下方为外键添加说明。</p>
            <div v-for="(relation, index) in relations" :key="index" class="wb-sql-knowledge-relation">
              <span>
                <code>{{ completeRelation(relation) ? sqlRelationshipLabel(relation) : '待完善的关系' }}</code>
                <small v-if="!relationAvailable(relation)" class="wb-sql-muted">当前表结构中缺少关联字段。</small>
              </span>
              <div class="api-actions">
                <button class="btn secondary xs" type="button" :disabled="saving" @click="pickRelation(index)">编辑</button>
                <button class="btn ghost xs" type="button" :disabled="saving" @click="removeRelation(index)">移除</button>
              </div>
            </div>
            <section v-if="editingRelation" class="api-stack wb-sql-knowledge-relation-editor" aria-label="配置关系">
              <div class="wb-sql-knowledge-pair">
                <label class="field">来源表
                  <select v-model="editingRelation.from_table" class="select sm" aria-label="来源表" :disabled="saving || !schemaTables.length"
                    @change="editingRelation.columns.forEach(pair => pair.from_column = '')">
                    <option value="">选择来源表</option>
                    <option v-if="editingRelation.from_table && !schemaByName.has(editingRelation.from_table)" :value="editingRelation.from_table">{{ editingRelation.from_table }}</option>
                    <option v-for="item in schemaTables" :key="item.name" :value="item.name">{{ item.name }}</option>
                  </select>
                </label>
                <label class="field">目标表
                  <select v-model="editingRelation.to_table" class="select sm" aria-label="目标表" :disabled="saving || !schemaTables.length"
                    @change="editingRelation.columns.forEach(pair => pair.to_column = '')">
                    <option value="">选择目标表</option>
                    <option v-if="editingRelation.to_table && !schemaByName.has(editingRelation.to_table)" :value="editingRelation.to_table">{{ editingRelation.to_table }}</option>
                    <option v-for="item in schemaTables" :key="item.name" :value="item.name">{{ item.name }}</option>
                  </select>
                </label>
              </div>
              <div v-for="(pair, index) in editingRelation.columns" :key="index" class="wb-sql-knowledge-pair wb-sql-knowledge-match">
                <label class="field">来源字段
                  <select v-model="pair.from_column" class="select sm" :aria-label="'来源字段 ' + (index + 1)"
                    :disabled="saving || !fieldsFor(editingRelation.from_table).length">
                    <option value="">选择字段</option>
                    <option v-if="pair.from_column && !fieldsFor(editingRelation.from_table).some(field => field.name === pair.from_column)" :value="pair.from_column">{{ pair.from_column }}</option>
                    <option v-for="field in fieldsFor(editingRelation.from_table)" :key="field.name" :value="field.name">{{ field.name }}</option>
                  </select>
                </label>
                <label class="field">目标字段
                  <select v-model="pair.to_column" class="select sm" :aria-label="'目标字段 ' + (index + 1)"
                    :disabled="saving || !fieldsFor(editingRelation.to_table).length">
                    <option value="">选择字段</option>
                    <option v-if="pair.to_column && !fieldsFor(editingRelation.to_table).some(field => field.name === pair.to_column)" :value="pair.to_column">{{ pair.to_column }}</option>
                    <option v-for="field in fieldsFor(editingRelation.to_table)" :key="field.name" :value="field.name">{{ field.name }}</option>
                  </select>
                </label>
                <button class="icon-btn" type="button" :aria-label="'移除字段映射 ' + (index + 1)"
                  :disabled="saving || editingRelation.columns.length === 1" @click="editingRelation.columns.splice(index, 1)"><X :size="14" /></button>
              </div>
              <button class="btn secondary xs api-fit" type="button" :disabled="saving || !schemaTables.length || editingRelation.columns.length >= 32"
                @click="editingRelation.columns.push({ from_column: '', to_column: '' })">＋ 添加字段映射</button>
              <div class="wb-sql-knowledge-pair">
                <label class="field">关联类型
                  <select v-model="editingRelation.cardinality" class="select sm" aria-label="关联类型" :disabled="saving">
                    <option v-for="(label, key) in cardinalities" :key="key" :value="key">{{ label }}</option>
                  </select>
                </label>
                <label class="field">关系说明
                  <textarea v-model="editingRelation.description" class="textarea" rows="2" maxlength="1000"
                    :disabled="saving" placeholder="如 每个用户可以有多笔订单"></textarea>
                </label>
              </div>
            </section>

            <strong>数据库外键</strong>
            <p v-if="!catalog?.foreign_keys.length" class="wb-sql-muted">{{ syncing ? '正在读取外键…' : '当前库暂无可见外键。' }}</p>
            <div v-for="key in catalog?.foreign_keys ?? []" :key="key.from_table + ':' + key.name" class="wb-sql-knowledge-relation">
              <span><code>{{ sqlRelationshipLabel(key) }}</code><small class="wb-sql-muted">{{ key.name }}</small></span>
              <button class="btn secondary xs" type="button" :disabled="saving" @click="newRelation(key)">添加业务说明</button>
            </div>
          </div>
          <ApiSqlKnowledgeImport v-if="importVisited" v-show="page === 'import'" :path="path"
            :scope-key="document.scope_key" :disabled="saving" @apply="applyImport" />
        </template>
        <StatusMessage :message="saveError" />
        <StatusMessage :message="notice" tone="success" />
      </div>
      <footer class="wb-modal-foot">
        <span v-if="hasIncompleteRelation" class="wb-modal-foot-note">请补齐关系中的表和字段，或移除空白关系。</span>
        <span v-else-if="dirty" class="wb-modal-foot-note">有未保存的变更</span>
        <button class="btn secondary sm" type="button" :disabled="saving" @click="close">关闭</button>
        <button class="btn primary sm" type="button" :disabled="saving || !dirty || hasIncompleteRelation" @click="save">
          {{ saving ? '正在保存…' : '保存知识库' }}
        </button>
      </footer>
    </section>
  </div>
</template>
