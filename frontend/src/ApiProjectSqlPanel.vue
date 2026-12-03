<script setup lang="ts">
import { ref, shallowRef, watch } from 'vue'
import { useApiConfirmation } from './apiConfirmation'
import {
  apiRead, apiWrite, projectDatabasePath, type Collection, type JsonScalar,
  type ProjectDatabase, type ProjectDatabaseTable, type ProjectSqlResult,
} from './apiWorkspace'
import { describeError } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'

const props = defineProps<{ project: Collection; revision: number }>()
const emit = defineEmits<{ configure: [] }>()
const confirm = useApiConfirmation()
const databases = shallowRef<ProjectDatabase[]>([])
const selected = ref<number>()
const tables = shallowRef<ProjectDatabaseTable[]>([])
const sql = ref('')
const readOnly = ref(true)
const result = shallowRef<ProjectSqlResult>()
const loading = ref(false)
const loadingTables = ref(false)
const running = ref(false)
const listError = ref('')
const tableError = ref('')
const queryError = ref('')
let listRequest = 0
let tableRequest = 0

const path = (id?: number) => projectDatabasePath(props.project.id, id)

async function loadDatabases() {
  const requestId = ++listRequest
  loading.value = true
  listError.value = ''
  try {
    const items = await apiRead<ProjectDatabase[]>(path())
    if (requestId !== listRequest) return
    databases.value = items
    const next = items.some(item => item.id === selected.value) ? selected.value : items[0]?.id
    if (selected.value === next) void loadTables(next)
    else selected.value = next
  } catch (cause) {
    if (requestId === listRequest) listError.value = describeError(cause)
  } finally {
    if (requestId === listRequest) loading.value = false
  }
}

async function loadTables(id: number | undefined) {
  const requestId = ++tableRequest
  tables.value = []
  tableError.value = ''
  loadingTables.value = id !== undefined
  if (id === undefined) return
  try {
    const items = await apiRead<ProjectDatabaseTable[]>(path(id) + '/tables')
    if (requestId === tableRequest) tables.value = items
  } catch (cause) {
    if (requestId === tableRequest) tableError.value = describeError(cause)
  } finally {
    if (requestId === tableRequest) loadingTables.value = false
  }
}

function preview(table: ProjectDatabaseTable) {
  const quote = String.fromCharCode(96)
  sql.value = 'SELECT * FROM ' + quote + table.name.replaceAll(quote, quote + quote) + quote + ' LIMIT 20;'
}

async function execute() {
  const id = selected.value
  if (id === undefined || running.value || loading.value || !sql.value.trim()) return
  const query = { sql: sql.value, read_only: readOnly.value }
  const database = databases.value.find(item => item.id === id)
  running.value = true
  try {
    if (!query.read_only && !await confirm('将在「' + database?.name + '」以普通模式执行这条 SQL。', '确认执行 SQL')) return
    result.value = undefined
    queryError.value = ''
    result.value = await apiWrite<ProjectSqlResult>(path(id) + '/query', 'POST', query, 35_000)
  } catch (cause) {
    queryError.value = describeError(cause)
  } finally {
    running.value = false
  }
}

function cell(value: JsonScalar) {
  return value === null ? 'NULL' : String(value)
}

watch(selected, id => {
  result.value = undefined
  queryError.value = ''
  readOnly.value = true
  void loadTables(id)
})
watch(() => props.revision, () => {
  result.value = undefined
  queryError.value = ''
  readOnly.value = true
  void loadDatabases()
}, { immediate: true })
</script>

<template>
  <section class="api-stack" aria-label="项目 SQL 执行器">
    <header class="surface wb-db-toolbar">
      <div>
        <h2>SQL 执行器</h2>
        <p class="wb-modal-subtitle">项目 · {{ project.name }}</p>
      </div>
      <label v-if="databases.length" class="field">数据库连接
        <select v-model="selected" class="select" :disabled="running || loading">
          <option v-for="item in databases" :key="item.id" :value="item.id">{{ item.name }} · {{ item.database_name }}</option>
        </select>
      </label>
      <button class="btn secondary sm" type="button" :disabled="running" @click="emit('configure')">配置数据库</button>
    </header>

    <p v-if="loading && !databases.length" class="surface api-empty" role="status">正在加载数据库连接…</p>
    <div v-else-if="listError" class="api-stack">
      <StatusMessage :message="listError" />
      <button class="btn secondary sm api-fit" type="button" @click="loadDatabases">重试加载</button>
    </div>
    <p v-else-if="selected === undefined" class="surface api-empty">当前项目还没有数据库连接。保存连接后即可执行 SQL。</p>

    <div v-if="selected !== undefined" class="wb-sql-grid">
      <aside class="surface api-stack wb-db-section" aria-label="数据表及字段">
        <h3>数据表</h3>
        <p v-if="loadingTables" class="api-empty" role="status">正在加载数据表…</p>
        <template v-else-if="tableError">
          <StatusMessage :message="tableError" />
          <button class="btn secondary sm api-fit" type="button" @click="loadTables(selected)">重试加载数据表</button>
        </template>
        <p v-else-if="!tables.length" class="api-empty">当前账号没有可查看的数据表。</p>
        <div v-else class="wb-db-table-list">
          <details v-for="table in tables" :key="table.name">
            <summary class="mono">{{ table.name }}</summary>
            <div class="api-stack wb-db-table-fields">
              <button class="btn secondary sm api-fit" type="button" :disabled="running" @click="preview(table)">查询前 20 行</button>
              <dl class="wb-db-columns">
                <template v-for="column in table.columns" :key="column.name">
                  <dt class="mono">{{ column.name }}</dt>
                  <dd>{{ column.type }}{{ column.nullable ? '' : ' · 非空' }}{{ column.key ? ' · ' + column.key : '' }}</dd>
                </template>
              </dl>
            </div>
          </details>
        </div>
      </aside>

      <div class="api-stack">
        <form class="surface api-stack wb-db-section" @submit.prevent="execute">
          <label class="field">SQL 语句
            <textarea v-model="sql" class="input mono wb-sql-editor" rows="8" maxlength="32000" spellcheck="false"
              placeholder="SELECT * FROM orders LIMIT 20;" :disabled="running"
              @keydown.ctrl.enter.prevent="execute" @keydown.meta.enter.prevent="execute"></textarea>
          </label>
          <div class="api-actions">
            <label class="wb-db-toggle">
              <input v-model="readOnly" type="checkbox" :disabled="running"> 只读模式
            </label>
            <button type="submit" class="btn primary sm" :disabled="running || loading || !sql.trim()">
              {{ running ? '执行中…' : '执行 SQL' }}
            </button>
            <span v-if="!readOnly" class="wb-modal-subtitle">允许单条 INSERT、UPDATE、DELETE</span>
          </div>
        </form>

        <section class="surface api-stack wb-db-section" aria-label="SQL 结果" :aria-busy="running">
          <h3>执行结果</h3>
          <StatusMessage :message="queryError" />
          <p v-if="running" class="api-empty" role="status">正在执行 SQL…</p>
          <p v-else-if="result" class="wb-modal-subtitle" role="status">
            {{ result.affected_rows === null ? '返回 ' + result.row_count + ' 行' : '影响 ' + result.affected_rows + ' 行' }}
            · {{ result.duration_ms }} 毫秒{{ result.truncated ? ' · 结果已截断' : '' }}
          </p>
          <p v-else-if="!queryError" class="api-empty">执行 SQL 后在这里查看结果。</p>
          <div v-if="result?.columns.length" class="wb-db-table-scroll wb-db-results">
            <table class="kv-table" aria-label="查询结果">
              <thead><tr><th v-for="(column, index) in result.columns" :key="index" scope="col">{{ column }}</th></tr></thead>
              <tbody>
                <tr v-for="(row, index) in result.rows" :key="index">
                  <td v-for="(value, column) in row" :key="column" class="mono">{{ cell(value) }}</td>
                </tr>
                <tr v-if="!result.rows.length"><td :colspan="result.columns.length">没有匹配的数据。</td></tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </div>
  </section>
</template>
