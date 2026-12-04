<script setup lang="ts">
import { computed, reactive, ref, shallowRef, watch } from 'vue'
import { BookOpen, ChevronLeft, ChevronRight, Database, History, Play, Plus, RefreshCw, Search, Sparkles, Table2, X } from '@lucide/vue'
import { useApiConfirmation } from './apiConfirmation'
import ApiSqlAiPanel from './ApiSqlAiPanel.vue'
import ApiSqlDataGrid from './ApiSqlDataGrid.vue'
import ApiSqlEditor from './ApiSqlEditor.vue'
import {
  apiRead, apiWrite, projectDatabasePath, projectDatabaseWaitMs, type Collection, type ProjectDatabase, type ProjectDatabaseTable,
  type ProjectSqlHistory, type ProjectSqlMode, type ProjectSqlRun, type ProjectTablePage,
} from './apiWorkspace'
import { describeError } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'

type QueryTab = {
  kind: 'query'; key: string; name: string; sql: string; selection: string; pane: string
  executing: boolean; error: string; result?: ProjectSqlRun; snapshotId?: number
}
type TableTab = {
  kind: 'table'; key: string; name: string; view: 'data' | 'structure'; page: number; pageSize: number
  column: string; keyword: string; appliedColumn: string; appliedKeyword: string
  data?: ProjectTablePage; loading: boolean; error: string; requestId: number
}
type ConsoleTab = QueryTab | TableTab
type Workspace = {
  connectionId: number; tabs: ConsoleTab[]; active: string; tables: ProjectDatabaseTable[]; nextQuery: number
  schemaLoading: boolean; schemaError: string; history: ProjectSqlHistory[]; historyLoading: boolean; historyError: string
  snapshotLoading: boolean
}

const props = defineProps<{ project: Collection; revision: number }>()
const emit = defineEmits<{ configure: []; openKnowledge: [connection: ProjectDatabase, table?: string] }>()
const confirm = useApiConfirmation()
const databases = shallowRef<ProjectDatabase[]>([])
const selected = ref<number>()
const workspaces = reactive(new Map<number, Workspace>())
const loading = ref(false)
const error = ref('')
const tableFilter = ref('')
const aiOpen = ref(false)
let listRequest = 0

const connection = computed(() => databases.value.find(item => item.id === selected.value))
const aiScope = computed(() => {
  const target = connection.value
  return target && JSON.stringify([target.id, target.host, target.port, target.database_name, target.username])
})
const workspace = computed(() => selected.value === undefined ? undefined : workspaces.get(selected.value))
const active = computed(() => workspace.value?.tabs.find(item => item.key === workspace.value?.active))
const query = computed(() => active.value?.kind === 'query' ? active.value : undefined)
const table = computed(() => active.value?.kind === 'table' ? active.value : undefined)
const fields = computed(() => workspace.value?.tables.find(item => item.name === table.value?.name)?.columns ?? [])
const resultSet = computed(() => {
  const current = query.value
  if (!current?.pane.startsWith('result:')) return undefined
  return current.result?.results[Number(current.pane.slice(7))]
})
const tables = computed(() => {
  const term = tableFilter.value.trim().toLowerCase()
  return workspace.value?.tables.filter(item => item.name.toLowerCase().includes(term)) ?? []
})
const running = computed(() => workspace.value?.tabs.some(item => item.kind === 'query' && item.executing) ?? false)
const path = (id?: number) => projectDatabasePath(props.project.id, id)
const historyLabels = { finished: '已完成', error: '执行出错', incomplete: '部分结果' }
const modeLabels = { script: '执行全部', selection: '执行选中', ai: 'AI 草稿' }

function activate(group: Workspace, tab: ConsoleTab) {
  group.active = tab.key
  if (tab.kind === 'query') tab.selection = ''
}

function addQuery(
  group: Workspace, sql = '', name?: string, snapshot?: ProjectSqlRun,
) {
  const number = group.nextQuery++
  const tab = reactive<QueryTab>({
    kind: 'query', key: 'query:' + number, name: name ?? '查询 ' + number, sql, selection: '',
    pane: snapshot?.results.length ? 'result:0' : 'messages', executing: false, error: '',
    result: snapshot, snapshotId: snapshot?.history_id ?? undefined,
  })
  group.tabs.push(tab)
  activate(group, tab)
  return tab
}

function closeTab(group: Workspace, tab: ConsoleTab) {
  if (tab.kind === 'query' && tab.executing) return
  const index = group.tabs.indexOf(tab)
  group.tabs.splice(index, 1)
  if (!group.tabs.length) addQuery(group)
  else if (group.active === tab.key) activate(group, group.tabs[Math.min(index, group.tabs.length - 1)])
}

async function loadSchema(group: Workspace) {
  if (group.schemaLoading) return
  group.schemaLoading = true
  group.schemaError = ''
  try {
    group.tables = await apiRead<ProjectDatabaseTable[]>(path(group.connectionId) + '/tables', projectDatabaseWaitMs.connection)
  } catch (cause) {
    group.schemaError = describeError(cause)
  } finally {
    group.schemaLoading = false
  }
}

function workspaceFor(id: number) {
  const existing = workspaces.get(id)
  if (existing) return existing
  const group = reactive<Workspace>({
    connectionId: id, tabs: [], active: '', tables: [], nextQuery: 1, schemaLoading: false, schemaError: '',
    history: [], historyLoading: false, historyError: '', snapshotLoading: false,
  })
  workspaces.set(id, group)
  addQuery(group)
  return group
}

async function loadConnections() {
  const requestId = ++listRequest
  loading.value = true
  error.value = ''
  try {
    const items = await apiRead<ProjectDatabase[]>(path())
    if (requestId !== listRequest) return
    databases.value = items
    const ids = new Set(items.map(item => item.id))
    for (const key of workspaces.keys()) {
      if (!ids.has(key)) workspaces.delete(key)
    }
    const next = selected.value !== undefined && ids.has(selected.value) ? selected.value : items[0]?.id
    if (next !== undefined && next === selected.value) void loadSchema(workspaceFor(next))
    else selected.value = next
  } catch (cause) {
    if (requestId === listRequest) error.value = describeError(cause)
  } finally {
    if (requestId === listRequest) loading.value = false
  }
}

async function loadTable(group: Workspace, tab: TableTab) {
  const requestId = ++tab.requestId
  tab.loading = true
  tab.error = ''
  const params = new URLSearchParams({ table: tab.name, page: String(tab.page), page_size: String(tab.pageSize) })
  if (tab.appliedColumn) params.set('column', tab.appliedColumn)
  if (tab.appliedKeyword) params.set('keyword', tab.appliedKeyword)
  try {
    const data = await apiRead<ProjectTablePage>(path(group.connectionId) + '/tables/data?' + params, projectDatabaseWaitMs.connection)
    if (requestId === tab.requestId) tab.data = data
  } catch (cause) {
    if (requestId === tab.requestId) {
      tab.data = undefined
      tab.error = describeError(cause)
    }
  } finally {
    if (requestId === tab.requestId) tab.loading = false
  }
}

function openTable(group: Workspace, name: string) {
  const existing = group.tabs.find(item => item.kind === 'table' && item.name === name)
  if (existing) {
    activate(group, existing)
    return
  }
  const tab = reactive<TableTab>({
    kind: 'table', key: 'table:' + name, name, view: 'data', page: 1, pageSize: 50,
    column: '', keyword: '', appliedColumn: '', appliedKeyword: '', loading: false, error: '', requestId: 0,
  })
  group.tabs.push(tab)
  activate(group, tab)
  void loadTable(group, tab)
}

function filterTable(group: Workspace, tab: TableTab) {
  tab.appliedColumn = tab.column
  tab.appliedKeyword = tab.keyword
  tab.page = 1
  void loadTable(group, tab)
}

function resetFilter(group: Workspace, tab: TableTab) {
  tab.column = ''
  tab.keyword = ''
  filterTable(group, tab)
}

function changePage(group: Workspace, tab: TableTab, page: number) {
  tab.page = page
  void loadTable(group, tab)
}

async function loadHistory(group: Workspace) {
  if (group.historyLoading) return
  group.historyLoading = true
  group.historyError = ''
  try {
    group.history = await apiRead<ProjectSqlHistory[]>(path(group.connectionId) + '/sql-runs')
  } catch (cause) {
    group.historyError = describeError(cause)
  } finally {
    group.historyLoading = false
  }
}

function showHistory(group: Workspace, tab: QueryTab) {
  tab.pane = 'history'
  void loadHistory(group)
}

function historyTime(value: string) {
  return new Date(value).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' })
}

async function openSnapshot(group: Workspace, history: ProjectSqlHistory) {
  const opened = group.tabs.find(item => item.kind === 'query' && item.snapshotId === history.id)
  if (opened) {
    activate(group, opened)
    return
  }
  group.snapshotLoading = true
  group.historyError = ''
  try {
    const result = await apiRead<ProjectSqlRun>(path(group.connectionId) + '/sql-runs/' + history.id)
    addQuery(group, result.sql, '快照 · ' + historyTime(history.created_at), result)
  } catch (cause) {
    group.historyError = describeError(cause)
  } finally {
    group.snapshotLoading = false
  }
}

async function run(group: Workspace, tab: QueryTab, sql: string, mode: ProjectSqlMode) {
  if (!sql.trim() || running.value) return
  tab.executing = true
  tab.error = ''
  tab.pane = 'messages'
  tab.result = undefined
  tab.snapshotId = undefined
  try {
    const result = await apiWrite<ProjectSqlRun>(path(group.connectionId) + '/sql-runs', 'POST', { sql, mode }, projectDatabaseWaitMs.execution)
    tab.result = result
    if (tab.pane === 'messages' && result.status === 'finished' && result.results.length) tab.pane = 'result:0'
    if (tab.pane === 'history') void loadHistory(group)
    void loadSchema(group)
  } catch (cause) {
    tab.error = describeError(cause)
  } finally {
    tab.executing = false
  }
}

function execute(selection: boolean) {
  if (!workspace.value || !query.value) return
  const tab = query.value
  void run(workspace.value, tab, selection ? tab.selection : tab.sql, selection ? 'selection' : 'script')
}

function placeDraft(sql: string) {
  const group = workspace.value
  if (!group) return undefined
  const tab = query.value
  if (tab && !tab.sql.trim() && !tab.executing && !tab.snapshotId) {
    tab.sql = sql
    return tab
  }
  return addQuery(group, sql)
}

async function runDraft(sql: string) {
  const group = workspace.value
  const target = connection.value
  const scope = aiScope.value
  if (!group || !target || running.value) return
  if (!await confirm('在「' + target.name + '」执行当前 AI 草稿？', '确认执行 AI 生成的 SQL')) return
  if (aiScope.value !== scope) return
  const tab = placeDraft(sql)
  if (tab) void run(group, tab, sql, 'ai')
}

watch(selected, id => {
  tableFilter.value = ''
  if (id !== undefined) void loadSchema(workspaceFor(id))
})
watch(() => props.revision, () => { void loadConnections() }, { immediate: true })
</script>

<template>
  <div class="wb-sql-console">
    <div class="wb-sql-connection-bar">
      <label v-if="databases.length" class="wb-sql-inline-field">
        <Database :size="15" /><span>数据库</span>
        <select v-model="selected" class="select sm" aria-label="数据库连接">
          <option v-for="item in databases" :key="item.id" :value="item.id">{{ item.name }} · {{ item.database_name }}</option>
        </select>
      </label>
      <button class="btn secondary sm" type="button" @click="emit('configure')">配置数据库</button>
      <button v-if="connection" class="btn secondary sm" type="button" @click="emit('openKnowledge', connection, table?.name)">
        <BookOpen :size="14" /> 数据库知识库
      </button>
      <button v-if="workspace" class="btn flow sm wb-sql-ai-toggle" type="button" :aria-expanded="aiOpen" @click="aiOpen = !aiOpen">
        <Sparkles :size="14" /> AI 生成 SQL
      </button>
    </div>

    <p v-if="loading && !workspace" class="wb-sql-empty" role="status">正在加载数据库连接…</p>
    <div v-else-if="error && !workspace" class="wb-sql-empty">
      <StatusMessage :message="error" />
      <button type="button" class="btn secondary sm" @click="loadConnections">重试加载</button>
    </div>
    <p v-else-if="!workspace" class="wb-sql-empty">当前项目还没有数据库连接。保存连接后即可查看表并执行 SQL。</p>

    <div v-if="workspace && active" class="wb-sql-content">
      <aside class="wb-sql-sidebar" aria-label="数据表">
        <div class="wb-sql-sidebar-head">
          <span><Table2 :size="15" /><strong>数据表</strong></span>
          <button type="button" class="icon-btn xs" aria-label="刷新数据表" title="刷新数据表"
            :disabled="workspace.schemaLoading" @click="loadSchema(workspace)"><RefreshCw :size="14" /></button>
        </div>
        <label class="wb-sql-tree-search">
          <Search :size="14" />
          <input v-model="tableFilter" class="input sm" aria-label="筛选表名" placeholder="筛选表名">
        </label>
        <StatusMessage :message="workspace.schemaError" />
        <p v-if="workspace.schemaLoading && !workspace.tables.length" class="wb-sql-muted" role="status">正在读取表结构…</p>
        <p v-else-if="!tables.length && !workspace.schemaError" class="wb-sql-muted">{{ tableFilter ? '没有匹配的表。' : '当前账号没有可查看的表。' }}</p>
        <div v-else class="wb-sql-table-tree">
          <button v-for="item in tables" :key="item.name" type="button" class="wb-sql-table-node mono"
            :aria-pressed="table?.name === item.name" :title="item.name" @click="openTable(workspace, item.name)">
            <Table2 :size="14" /><span>{{ item.name }}</span>
          </button>
        </div>
      </aside>

      <div class="wb-sql-main">
        <div class="wb-sql-documents">
          <div class="wb-sql-document-scroll" role="group" aria-label="查询与表页签">
            <div v-for="tab in workspace.tabs" :key="tab.key" class="wb-sql-document" :class="{ current: active.key === tab.key }">
              <button type="button" class="wb-sql-document-name" :aria-pressed="active.key === tab.key" :title="tab.name"
                @click="activate(workspace, tab)">
                <Table2 v-if="tab.kind === 'table'" :size="14" /><span v-else class="wb-sql-document-code">SQL</span>
                <span>{{ tab.name }}</span>
              </button>
              <button type="button" class="icon-btn xs" :aria-label="'关闭 ' + tab.name"
                :disabled="tab.kind === 'query' && tab.executing" @click="closeTab(workspace, tab)"><X :size="13" /></button>
            </div>
          </div>
          <button class="icon-btn" type="button" aria-label="新建查询" title="新建查询" @click="addQuery(workspace)"><Plus :size="17" /></button>
        </div>

        <section v-if="query" class="wb-sql-query" aria-label="查询编辑器">
          <div class="wb-sql-query-actions">
            <button class="btn primary sm" type="button" :disabled="running || !query.sql.trim()" title="Ctrl+Enter"
              @click="execute(false)"><Play :size="13" />执行全部</button>
            <button class="btn secondary sm" type="button" :disabled="running || !query.selection.trim()"
              title="Ctrl+Shift+Enter" @click="execute(true)">执行选中</button>
            <span v-if="query.snapshotId" class="pill indigo">历史快照</span>
            <span v-if="query.executing" class="wb-sql-muted" role="status">执行中…</span>
          </div>
          <div class="wb-sql-query-split">
            <ApiSqlEditor :key="query.key" v-model="query.sql" @selection="query.selection = $event" @execute="execute" />
            <div class="wb-sql-outcome">
              <div class="wb-sql-panes" role="group" aria-label="SQL 结果与历史">
                <button v-for="(result, index) in query.result?.results ?? []" :key="index" type="button"
                  :aria-pressed="query.pane === 'result:' + index" @click="query.pane = 'result:' + index">
                  结果 {{ index + 1 }}<span>{{ result.row_count }}</span>
                </button>
                <button type="button" :aria-pressed="query.pane === 'messages'" @click="query.pane = 'messages'">执行消息</button>
                <button type="button" :aria-pressed="query.pane === 'history'" @click="showHistory(workspace, query)">
                  <History :size="13" />历史记录
                </button>
                <span v-if="query.result" class="wb-sql-duration">{{ query.result.duration_ms }} ms</span>
              </div>
              <section v-if="query.pane === 'history'" class="wb-sql-pane" aria-label="历史记录">
                <StatusMessage :message="workspace.historyError" />
                <p v-if="workspace.historyLoading || workspace.snapshotLoading" class="wb-sql-muted" role="status">正在读取历史记录…</p>
                <p v-else-if="!workspace.history.length && !workspace.historyError" class="wb-sql-muted">当前连接还没有执行记录。</p>
                <button v-for="item in workspace.history" :key="item.id" type="button" class="wb-sql-history-row"
                  :disabled="workspace.snapshotLoading" @click="openSnapshot(workspace, item)">
                  <span>{{ historyTime(item.created_at) }}</span>
                  <span class="pill" :class="item.status === 'error' ? 'err' : 'neutral'">{{ historyLabels[item.status] }}</span>
                  <span>{{ modeLabels[item.mode] }} · {{ item.result_count }} 个结果</span>
                  <span>{{ item.duration_ms }} ms</span>
                </button>
              </section>
              <section v-else-if="query.pane === 'messages'" class="wb-sql-pane" aria-label="执行消息" aria-live="polite">
                <StatusMessage :message="query.error" />
                <p v-if="query.executing" class="wb-sql-muted">正在等待 MySQL 返回结果…</p>
                <p v-else-if="!query.result && !query.error" class="wb-sql-muted">执行 SQL 后在此查看结果与用时。</p>
                <div v-for="message in query.result?.messages ?? []" :key="message.index" class="wb-sql-message" :class="message.level">
                  <span class="mono">{{ message.index }}</span><span>{{ message.text }}</span>
                  <span v-if="message.warning_count" class="pill warn">{{ message.warning_count }} 个警告</span>
                  <span class="mono">{{ message.duration_ms }} ms</span>
                </div>
                <p v-if="query.result && query.result.history_id === null" class="wb-sql-muted">本次执行的历史快照保存失败。</p>
              </section>
              <section v-else-if="resultSet" class="wb-sql-result" aria-label="结果集">
                <ApiSqlDataGrid :columns="resultSet.columns" :rows="resultSet.rows" label="查询结果" />
                <p class="wb-sql-statusline">返回 {{ resultSet.row_count }} 行{{ resultSet.truncated ? ' · 已截断' : '' }}</p>
              </section>
            </div>
          </div>
        </section>

        <section v-else-if="table" class="wb-sql-table-view" :aria-label="table.name">
          <div class="wb-sql-table-bar">
            <div class="segmented">
              <button type="button" :class="{ active: table.view === 'data' }" @click="table.view = 'data'">数据视图</button>
              <button type="button" :class="{ active: table.view === 'structure' }" @click="table.view = 'structure'">表结构</button>
            </div>
            <button class="btn secondary sm" type="button" :disabled="table.loading"
              @click="table.view === 'data' ? loadTable(workspace, table) : loadSchema(workspace)"><RefreshCw :size="13" />刷新</button>
          </div>
          <template v-if="table.view === 'data'">
            <form class="wb-sql-filter" @submit.prevent="filterTable(workspace, table)">
              <select v-model="table.column" class="select sm" aria-label="筛选字段">
                <option value="">首列</option>
                <option v-for="field in fields" :key="field.name" :value="field.name">{{ field.name }}</option>
              </select>
              <input v-model="table.keyword" class="input sm" aria-label="筛选数据" maxlength="200" placeholder="包含关键字">
              <button class="btn secondary sm" type="submit" :disabled="table.loading">筛选</button>
              <button v-if="table.appliedColumn || table.appliedKeyword" class="btn ghost sm" type="button"
                :disabled="table.loading" @click="resetFilter(workspace, table)">清除</button>
            </form>
            <StatusMessage :message="table.error" />
            <p v-if="table.loading" class="wb-sql-statusline" role="status">正在读取表数据…</p>
            <ApiSqlDataGrid v-if="table.data" :columns="table.data.columns" :rows="table.data.rows" :label="table.name + ' 数据'" />
            <div v-if="table.data" class="wb-sql-pagination">
              <span>第 {{ table.page }} 页 · {{ table.data.rows.length }} 行{{ table.data.truncated ? ' · 已截断' : '' }}</span>
              <select v-model.number="table.pageSize" class="select sm" aria-label="每页行数" :disabled="table.loading"
                @change="changePage(workspace, table, 1)">
                <option :value="20">20 行/页</option><option :value="50">50 行/页</option><option :value="100">100 行/页</option>
              </select>
              <button class="icon-btn" type="button" aria-label="上一页" :disabled="table.loading || table.page === 1"
                @click="changePage(workspace, table, table.page - 1)"><ChevronLeft :size="16" /></button>
              <button class="icon-btn" type="button" aria-label="下一页" :disabled="table.loading || !table.data.has_more || table.page >= 10000"
                @click="changePage(workspace, table, table.page + 1)"><ChevronRight :size="16" /></button>
            </div>
          </template>
          <div v-else class="wb-sql-grid-scroll">
            <table class="kv-table wb-sql-data-grid" :aria-label="table.name + ' 表结构'">
              <thead><tr><th scope="col">字段名</th><th scope="col">类型</th><th scope="col">允许为空</th><th scope="col">键</th></tr></thead>
              <tbody>
                <tr v-for="field in fields" :key="field.name">
                  <td class="mono">{{ field.name }}</td><td class="mono">{{ field.type }}</td>
                  <td>{{ field.nullable ? '是' : '否' }}</td><td>{{ field.key || '—' }}</td>
                </tr>
                <tr v-if="!fields.length"><td colspan="4">当前没有可显示的字段。</td></tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>

      <ApiSqlAiPanel v-if="aiOpen && connection" :key="aiScope" :project-id="project.id" :database-id="connection.id"
        :database-name="connection.database_name" :focused-table="table?.name" :running="running"
        @close="aiOpen = false" @fill="placeDraft" @run="runDraft" />
    </div>
  </div>
</template>
