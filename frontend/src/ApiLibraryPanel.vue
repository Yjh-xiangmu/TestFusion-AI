<script setup lang="ts">
import { useApiConfirmation } from './apiConfirmation'
import { onMounted, ref } from 'vue'
import { describeError, ApiError } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'
import { apiRead, apiWrite, parseScalarInput, type DataRow, type Environment, type JsonScalar, type Library, type SavedVariable } from './apiWorkspace'

type VariableRow = { name: string; originalName: string; value: string; secret: boolean; preserve: boolean; configured: boolean }
type DataSheet = { id: number; name: string; rows: DataRow[] }
const props = defineProps<{ mode: 'environments' | 'datasets'; library: Library }>()
const emit = defineEmits<{ refresh: [] }>()
const confirm = useApiConfirmation()
const environmentId = ref<number | null>(null)
const environmentMode = ref<'workbench' | 'environment'>('workbench')
const environmentName = ref('')
const targetId = ref('')
const variables = ref<VariableRow[]>([])
const datasetId = ref<number>()
const datasetName = ref('')
const columns = ref<string[]>([])
const rows = ref<Record<string, string>[]>([])
const columnName = ref('')
const format = ref<'csv' | 'json'>('csv')
const input = ref('')
const busy = ref(false)
const error = ref('')
const notice = ref('')

function loadVariables(items: SavedVariable[]) {
  variables.value = items.map(item => ({
    name: item.name, originalName: item.name, value: item.secret ? '' : formatCell(item.value),
    secret: item.secret, preserve: item.secret, configured: item.configured,
  }))
}

function chooseScope(environment?: Environment) {
  error.value = ''
  notice.value = ''
  environmentMode.value = environment ? 'environment' : 'workbench'
  environmentId.value = environment?.id ?? null
  environmentName.value = environment?.name ?? ''
  targetId.value = environment?.target_id ?? ''
  loadVariables(environment?.variables ?? props.library.variables)
}

function newEnvironment() {
  chooseScope()
  environmentMode.value = 'environment'
  targetId.value = props.library.targets[0]?.id ?? ''
  loadVariables([])
}

function newVariable() {
  variables.value.push({ name: '', originalName: '', value: '', secret: false, preserve: false, configured: false })
}

function formatCell(value: JsonScalar) {
  return JSON.stringify(value)
}

async function operation(callback: () => Promise<void>) {
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    await callback()
  } catch (failure) {
    error.value = failure instanceof ApiError ? describeError(failure) : failure instanceof Error ? failure.message : '操作失败。'
  } finally {
    busy.value = false
  }
}

async function saveVariables() {
  await operation(async () => {
    const payload = variables.value.map(item => {
      const name = item.name.trim()
      if (!/^[A-Za-z_][A-Za-z0-9_]{0,31}$/.test(name)) throw new Error('变量名需以字母或下划线开头，最长 32 个字符。')
      if (item.preserve && name !== item.originalName) throw new Error('变更敏感变量名时请重新填写值。')
      return { name, secret: item.secret, ...(item.preserve ? {} : { value: item.secret ? item.value : parseScalarInput(item.value) }) }
    })
    if (environmentMode.value === 'workbench') {
      const result = await apiWrite<{ variables: SavedVariable[] }>('/variables', 'PUT', { variables: payload })
      loadVariables(result.variables)
    } else {
      const id = environmentId.value
      const result = await apiWrite<Environment>(id === null ? '/environments' : '/environments/' + id, id === null ? 'POST' : 'PUT', {
        name: environmentName.value.trim(), target_id: targetId.value, variables: payload,
      })
      chooseScope(result)
    }
    emit('refresh')
    notice.value = '已保存变量设置。'
  })
}

async function deleteEnvironment() {
  const id = environmentId.value
  if (id === null || !await confirm('删除「' + environmentName.value + '」及其环境变量？')) return
  await operation(async () => {
    await apiWrite('/environments/' + id, 'DELETE')
    chooseScope()
    emit('refresh')
    notice.value = '已删除环境。'
  })
}

function showRows(data: DataRow[]) {
  columns.value = Object.keys(data[0] ?? {})
  rows.value = data.map(row => Object.fromEntries(Object.entries(row).map(([name, value]) => [name, formatCell(value)])))
}

function chooseNewDataset() {
  datasetId.value = undefined
  datasetName.value = ''
  showRows([])
  input.value = ''
  columnName.value = ''
  error.value = ''
  notice.value = ''
}

async function openDataset(id: number) {
  await operation(async () => {
    const dataset = await apiRead<DataSheet>('/datasets/' + id)
    datasetId.value = dataset.id
    datasetName.value = dataset.name
    showRows(dataset.rows)
    input.value = ''
    columnName.value = ''
  })
}

async function readDataFile(event: Event) {
  const field = event.target as HTMLInputElement
  const file = field.files?.[0]
  field.value = ''
  if (!file) return
  await operation(async () => {
    if (file.size > 256 * 1024) throw new Error('数据文件最多 256 KiB。')
    format.value = file.name.toLowerCase().endsWith('.json') ? 'json' : 'csv'
    input.value = await file.text()
    notice.value = '已读入文件。点击「解析到表格」预览。'
  })
}

async function parseDataset() {
  if (rows.value.length && !await confirm('用解析结果替换当前编辑中的表格？')) return
  await operation(async () => {
    const payload = await apiWrite<{ rows: DataRow[] }>('/datasets/parse', 'POST', { format: format.value, text: input.value })
    showRows(payload.rows)
    notice.value = '已解析 ' + payload.rows.length + ' 行。'
  })
}

function addColumn() {
  const name = columnName.value.trim()
  if (!/^[A-Za-z_][A-Za-z0-9_]{0,31}$/.test(name) || name === '__proto__' || columns.value.includes(name)) {
    error.value = '列名需为唯一的变量名，以字母或下划线开头，最长 32 个字符。'
    return
  }
  if (columns.value.length >= 24) return
  columns.value.push(name)
  rows.value.forEach(row => { row[name] = '' })
  if (!rows.value.length) addRow()
  columnName.value = ''
  error.value = ''
}

function removeColumn(name: string) {
  columns.value = columns.value.filter(column => column !== name)
  for (const row of rows.value) delete row[name]
}

function addRow() {
  if (rows.value.length < 100) rows.value.push(Object.fromEntries(columns.value.map(column => [column, ''])))
}

async function saveDataset() {
  await operation(async () => {
    if (!datasetName.value.trim() || !columns.value.length || !rows.value.length) throw new Error('请填写数据集名称和至少一行数据。')
    const id = datasetId.value
    const response = await apiWrite<DataSheet>(id ? '/datasets/' + id : '/datasets', id ? 'PUT' : 'POST', {
      name: datasetName.value.trim(),
      rows: rows.value.map(row => Object.fromEntries(columns.value.map(column => [column, parseScalarInput(row[column] ?? '')]))),
    })
    datasetId.value = response.id
    showRows(response.rows)
    emit('refresh')
    notice.value = '已保存数据集。'
  })
}

async function deleteDataset() {
  const id = datasetId.value
  if (!id || !await confirm('删除「' + datasetName.value + '」？已提交的批量任务仍保留其数据快照。')) return
  await operation(async () => {
    await apiWrite('/datasets/' + id, 'DELETE')
    chooseNewDataset()
    emit('refresh')
    notice.value = '已删除数据集。'
  })
}

onMounted(() => { if (props.mode === 'environments') chooseScope() })
</script>

<template>
  <div class="api-stack">
    <StatusMessage :message="error || notice" :tone="error ? 'error' : 'success'" />
    <div v-if="mode === 'environments'" class="api-two-columns">
      <section class="surface api-card">
        <div class="api-section-heading"><h2>变量范围</h2><button class="button secondary" type="button" :disabled="busy" @click="newEnvironment">新建环境</button></div>
        <div class="api-record-list">
          <button type="button" :aria-pressed="environmentMode === 'workbench'" :disabled="busy" @click="chooseScope()">工作区变量</button>
          <button v-for="item in library.environments" :key="item.id" type="button" :aria-pressed="environmentId === item.id" :disabled="busy" @click="chooseScope(item)">
            <strong>{{ item.name }}</strong><span class="api-muted">{{ item.authorized ? item.target_id : '目标未开放' }}</span>
          </button>
        </div>
        <p class="api-muted">同名变量按本次运行、测试数据集、测试环境、工作区的顺序取值。</p>
      </section>
      <form class="surface api-card" @submit.prevent="saveVariables">
        <h2>{{ environmentMode === 'workbench' ? '工作区变量' : '测试环境' }}</h2>
        <div v-if="environmentMode === 'environment'" class="api-columns">
          <label class="field">环境名称<input v-model="environmentName" required maxlength="80" :disabled="busy"></label>
          <label class="field">授权目标<select v-model="targetId" required :disabled="busy">
            <option value="" disabled>选择授权目标</option>
            <option v-if="targetId && !library.targets.some(item => item.id === targetId)" :value="targetId" disabled>{{ targetId }}（目标未开放）</option>
            <option v-for="item in library.targets" :key="item.id" :value="item.id">{{ item.name }} · {{ item.origin }}</option>
          </select></label>
        </div>
        <p class="api-muted">鉴权凭证请设为敏感值。普通值支持文本和 JSON 标量。</p>
        <div v-for="(item, index) in variables" :key="index" class="api-row">
          <div class="api-columns">
            <label class="field">变量名<input v-model="item.name" pattern="[A-Za-z_][A-Za-z0-9_]{0,31}" required maxlength="32" :disabled="busy"></label>
            <label class="field">变量值<input v-model="item.value" :type="item.secret ? 'password' : 'text'" :disabled="busy || item.preserve" :placeholder="item.preserve ? (item.configured ? '已加密保存' : '未设置') : '输入值'" maxlength="1024" autocomplete="off"></label>
          </div>
          <div class="api-actions">
            <label class="api-inline-check"><input v-model="item.secret" type="checkbox" :disabled="busy || item.preserve"> 敏感值</label>
            <button v-if="item.preserve" class="button secondary" type="button" :disabled="busy" @click="item.preserve = false">替换值</button>
            <button class="button secondary" type="button" :disabled="busy" @click="variables.splice(index, 1)">移除变量</button>
          </div>
        </div>
        <div class="api-actions">
          <button class="button secondary" type="button" :disabled="busy || variables.length >= 40" @click="newVariable">添加变量</button>
          <button class="button primary" type="submit" :disabled="busy || (environmentMode === 'environment' && !library.targets.some(target => target.id === targetId))">保存设置</button>
          <button v-if="environmentMode === 'environment' && environmentId !== null" class="button secondary api-danger" type="button" :disabled="busy" @click="deleteEnvironment">删除环境</button>
        </div>
      </form>
    </div>
    <template v-else>
      <section class="surface api-card">
        <div class="api-section-heading"><h2>测试数据集</h2><button class="button secondary" type="button" :disabled="busy" @click="chooseNewDataset">新建数据集</button></div>
        <div v-if="library.datasets.length" class="api-record-list">
          <button v-for="data in library.datasets" :key="data.id" type="button" :aria-pressed="datasetId === data.id" :disabled="busy" @click="openDataset(data.id)">
            <strong>{{ data.name }}</strong><span class="api-muted">{{ data.row_count }} 行 · {{ data.columns.length }} 列</span>
          </button>
        </div>
        <p v-else class="api-muted">还没有数据集。可以添加列和行，或从 CSV、JSON 导入。</p>
      </section>
      <section class="surface api-card">
        <h2>{{ datasetId ? '编辑数据集' : '新建数据集' }}</h2>
        <label class="field">数据集名称<input v-model="datasetName" maxlength="80" :disabled="busy"></label>
        <details>
          <summary>导入 CSV 或 JSON</summary>
          <div class="api-stack">
            <div class="api-columns">
              <label class="field">格式<select v-model="format" :disabled="busy"><option value="csv">CSV</option><option value="json">JSON 数组</option></select></label>
              <label class="field">文件<input type="file" accept=".csv,.json,text/csv,application/json" :disabled="busy" @change="readDataFile"></label>
            </div>
            <label class="field">粘贴数据<textarea v-model="input" rows="4" maxlength="262144" spellcheck="false" :disabled="busy" :placeholder="format === 'csv' ? 'item_id,quantity' : '[{&quot;item_id&quot;: 1, &quot;quantity&quot;: 2}]'"></textarea></label>
            <button class="button secondary api-fit" type="button" :disabled="busy || !input.trim()" @click="parseDataset">解析到表格</button>
          </div>
        </details>
        <form class="api-actions" @submit.prevent="addColumn">
          <input v-model="columnName" aria-label="新增数据列名称" placeholder="变量名，例如 item_id" maxlength="32" :disabled="busy">
          <button type="submit" class="button secondary" :disabled="busy || !columnName.trim() || columns.length >= 24">添加列</button>
          <button type="button" class="button secondary" :disabled="busy || !columns.length || rows.length >= 100" @click="addRow">添加行</button>
        </form>
        <p class="api-muted">每一行会独立运行。字符串可加双引号，数字、布尔值和 null 采用 JSON 写法。请在环境变量中保存凭证。</p>
        <div v-if="columns.length" class="api-scroll">
          <table class="api-table">
            <thead><tr><th scope="col">行</th><th v-for="column in columns" :key="column" scope="col">
              <div class="api-actions"><code>{{ column }}</code><button class="button secondary" type="button" :disabled="busy" :aria-label="'删除列 ' + column" @click="removeColumn(column)">移除</button></div>
            </th><th scope="col">操作</th></tr></thead>
            <tbody><tr v-for="(row, index) in rows" :key="index">
              <th scope="row">{{ index + 1 }}</th>
              <td v-for="column in columns" :key="column"><input v-model="row[column]" :aria-label="'第 ' + (index + 1) + ' 行 ' + column" maxlength="1024" :disabled="busy"></td>
              <td><button class="button secondary" type="button" :disabled="busy" :aria-label="'删除第 ' + (index + 1) + ' 行'" @click="rows.splice(index, 1)">移除</button></td>
            </tr></tbody>
          </table>
        </div>
        <div class="api-actions">
          <button class="button primary" type="button" :disabled="busy || !datasetName.trim() || !rows.length || !columns.length" @click="saveDataset">保存数据集</button>
          <button v-if="datasetId" class="button secondary api-danger" type="button" :disabled="busy" @click="deleteDataset">删除数据集</button>
        </div>
      </section>
    </template>
  </div>
</template>
