<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import { ChevronDown, Folder, Search } from '@lucide/vue'
import StatusMessage from './shared/StatusMessage.vue'
import { describeError } from './shared/session'
import { useApiConfirmation } from './apiConfirmation'
import {
  apiWrite, changeTreeNode,
  type ApiCase, type Collection, type Library, type Scenario, type Scope, type TreeAnchor, type TreeChange,
  type TreeLocation, type TreeNode,
} from './apiWorkspace'

type Row = {
  key: string; kind: 'project' | 'module' | 'flow' | 'case' | 'unclassified'
  id: number; name: string; location: TreeLocation; children: Row[]
  item?: ApiCase; flow?: Scenario; stepIndex?: number
  variableCount?: number
}
type ShownRow = Row & { depth: number }
type Draft = { kind: 'project' | 'module' | 'flow' | 'case'; name: string; location: TreeLocation; row?: Row }
type Hint = { key: string; side: 'before' | 'after' | 'inside' }
const props = defineProps<{
  library: Library; cases: ApiCase[]; scenarios: Scenario[]
  activeCase?: number; activeFlow?: number; disabled: boolean
}>()
const emit = defineEmits<{
  select: [item: ApiCase, flow?: Scenario, index?: number]
  openFlow: [item: Scenario, importSteps?: boolean]
  newCase: [location: TreeLocation]
  deleteCase: [item: ApiCase]
  refresh: []
  export: [scope: { collection_id: number }]
  runProject: [id: number, label: string]
  openPool: [scope: Scope]
  configureDatabase: [project: Collection]
  openSql: [project: Collection]
}>()

const empty: TreeLocation = { project_id: null, module_id: null }
const confirm = useApiConfirmation()
const search = ref('')
const collapsed = reactive<Record<string, boolean>>({})
const busy = ref(false)
const error = ref('')
const notice = ref('')
const editor = ref<Draft>()
const menu = ref<{ row: Row; mode: 'add' | 'actions'; x: number; y: number }>()
const copyFrom = ref<Row>()
const copyTo = ref<TreeLocation>({ ...empty })
const dragged = ref<Row>()
const hover = ref<Hint>()
let expandTimer: number | undefined
const dragType = 'application/x-testfusion-workbench-node'
const locked = computed(() => props.disabled || busy.value)
const keyword = computed(() => search.value.trim().toLowerCase())
const byCase = computed(() => new Map(props.cases.map(item => [item.id, item])))

function caseRow(item: ApiCase, location: TreeLocation, flow?: Scenario, stepIndex?: number): Row {
  return {
    key: flow ? 'step-' + flow.id + '-' + stepIndex + '-' + item.id : 'case-' + item.id,
    kind: 'case', id: item.id, name: item.name, location, children: [], item, flow, stepIndex,
  }
}

function rowsAt(project: number | null, module: number | null): Row[] {
  const location = { project_id: project, module_id: module }
  const leaves = props.cases.filter(item => !item.flow_id && item.collection_id === project && item.folder_id === module)
    .map(item => caseRow(item, location))
  const flows = props.scenarios.filter(item => (item.collection_id ?? null) === project && (item.folder_id ?? null) === module)
    .map(flow => {
      const children = flow.steps.flatMap((step, index) => {
        const item = byCase.value.get(step.case_id)
        return item ? [caseRow(item, { ...location, flow_id: flow.id }, flow, index)] : []
      })
      return { key: 'flow-' + flow.id, id: flow.id, name: flow.name, kind: 'flow' as const, location, children, flow }
    })
  return [...leaves, ...flows].sort((first: Row, second: Row) =>
    (first.item?.sort_order || first.flow?.sort_order || 1e9) - (second.item?.sort_order || second.flow?.sort_order || 1e9)
    || first.id - second.id || first.kind.localeCompare(second.kind),
  )
}

const roots = computed<Row[]>(() => [
  ...props.library.collections.map((project): Row => ({
    key: 'project-' + project.id, kind: 'project', id: project.id, name: project.name,
    variableCount: project.variable_count,
    location: { project_id: project.id, module_id: null },
    children: [
      ...props.library.folders.filter(module => module.collection_id === project.id).map((module): Row => ({
        key: 'module-' + module.id, kind: 'module', id: module.id, name: module.name,
        variableCount: module.variable_count, location: { project_id: project.id, module_id: module.id },
        children: rowsAt(project.id, module.id),
      })),
      ...rowsAt(project.id, null),
    ],
  })),
  { key: 'unclassified', kind: 'unclassified', id: 0, name: '未归类', location: empty, children: rowsAt(null, null) },
])

function matches(row: Row) {
  return (row.name + ' ' + (row.item?.request.method ?? '') + ' ' + (row.item?.request.path ?? ''))
    .toLowerCase().includes(keyword.value)
}

function branchMatches(row: Row): boolean {
  return matches(row) || row.children.some(branchMatches)
}

const visibleRows = computed(() => {
  const rows: ShownRow[] = []
  const filter = !!keyword.value && !dragged.value
  function visit(row: Row, depth: number, parentMatched = false) {
    if (row.kind === 'unclassified' && !row.children.length && !dragged.value) return
    if (filter && !parentMatched && !branchMatches(row)) return
    rows.push({ ...row, depth })
    if (!collapsed[row.key] || filter) {
      for (const child of row.children) visit(child, depth + 1, parentMatched || matches(row))
    }
  }
  for (const row of roots.value) visit(row, 0)
  return rows
})

const branches = computed(() => {
  const result: Row[] = []
  function collect(row: Row) {
    if (row.kind === 'case') return
    result.push(row)
    row.children.forEach(collect)
  }
  roots.value.forEach(collect)
  return result
})
const anyCollapsed = computed(() => branches.value.some(row => collapsed[row.key]))
const copyModules = computed(() => props.library.folders.filter(module => module.collection_id === copyTo.value.project_id))
const copyFlows = computed(() => props.scenarios.filter(flow => (flow.folder_id ?? null) === copyTo.value.module_id
  && (flow.collection_id ?? null) === copyTo.value.project_id))

function activate(row: Row) {
  if (row.kind === 'case' && row.item) emit('select', row.item, row.flow, row.stepIndex)
  else if (row.kind === 'flow' && row.flow) emit('openFlow', row.flow)
  else collapsed[row.key] = !collapsed[row.key]
}

function openMenu(event: MouseEvent, row: Row, mode: 'add' | 'actions') {
  if (locked.value) return
  const bounds = (event.currentTarget as HTMLElement).getBoundingClientRect()
  const usePointer = event.type === 'contextmenu'
  const menuHeight = row.kind === 'project' && mode === 'actions' ? 230 : 190
  menu.value = {
    row, mode, x: Math.max(8, Math.min(window.innerWidth - 208, usePointer ? event.clientX : bounds.right - 12)),
    y: Math.max(8, Math.min(window.innerHeight - menuHeight, usePointer ? event.clientY : bounds.bottom + 4)),
  }
}

function openNewProject() {
  editor.value = { kind: 'project', name: '', location: empty }
}

function toggleBranches() {
  const expand = anyCollapsed.value
  for (const row of branches.value) collapsed[row.key] = !expand
}

defineExpose({ openNewProject })

async function operation(action: () => Promise<void>) {
  if (locked.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try { await action() }
  catch (failure) { error.value = describeError(failure) }
  finally { busy.value = false }
}

async function saveEditor() {
  const draft = editor.value
  const name = draft?.name.trim()
  if (!draft || !name) return
  await operation(async () => {
    const { row, location } = draft
    if (draft.kind === 'project') {
      await apiWrite(row ? '/collections/' + row.id : '/collections', row ? 'PUT' : 'POST', { name })
    } else if (draft.kind === 'module') {
      await apiWrite(row ? '/folders/' + row.id : '/folders', row ? 'PUT' : 'POST', row ? { name } : { name, collection_id: location.project_id })
      collapsed['project-' + location.project_id] = false
    } else if (draft.kind === 'flow') {
      const existing = row?.flow
      if (existing) {
        await apiWrite('/scenarios/' + existing.id, 'PUT', { name, steps: existing.steps, failure_policy: existing.failure_policy })
      } else {
        const flow = await apiWrite<Scenario>('/scenarios', 'POST', {
          name, steps: [], collection_id: location.project_id, folder_id: location.module_id,
        })
        collapsed['module-' + location.module_id] = false
        emit('openFlow', flow)
      }
    } else if (row?.item) {
      const item = row.item
      await apiWrite('/cases/' + item.id, 'PUT', {
        name, request: item.request, analysis: item.analysis ?? null,
        collection_id: item.collection_id, folder_id: item.folder_id,
      })
    }
    editor.value = undefined
    emit('refresh')
  })
}

function nodeFor(row: Row): TreeNode {
  const kind = row.kind === 'flow' ? 'flow' : 'case'
  return { kind, id: row.id, ...(row.stepIndex === undefined ? {} : {
    source_flow_id: row.flow?.id, source_step_index: row.stepIndex,
  }) }
}

async function change(action: 'move' | 'copy', row: Row, destination: TreeLocation, anchor?: TreeAnchor) {
  await operation(async () => {
    const body: TreeChange = { ...nodeFor(row), destination, anchor }
    const result = await changeTreeNode(action, body, confirm)
    if (!result) return
    if (destination.project_id !== null) collapsed['project-' + destination.project_id] = false
    if (destination.module_id !== null) collapsed['module-' + destination.module_id] = false
    if (destination.flow_id) collapsed['flow-' + destination.flow_id] = false
    else if (destination.project_id === null) collapsed.unclassified = false
    copyFrom.value = undefined
    notice.value = action === 'copy' ? '已复制到目标位置。' : '已保存新位置。'
    emit('refresh')
  })
}

function openCopy(row: Row) {
  copyFrom.value = row
  copyTo.value = { ...row.location, flow_id: null }
}

async function remove(row: Row) {
  if (row.item) {
    emit('deleteCase', row.item)
    return
  }
  if (!await confirm('删除「' + row.name + '」？')) return
  await operation(async () => {
    const endpoint = row.kind === 'project' ? '/collections/' : row.kind === 'module' ? '/folders/' : '/scenarios/'
    await apiWrite(endpoint + row.id, 'DELETE')
    emit('refresh')
  })
}

function action(kind: string) {
  const row = menu.value?.row
  menu.value = undefined
  if (!row) return
  if (kind === 'rename' && row.kind !== 'unclassified') {
    editor.value = { kind: row.kind, name: row.name, location: row.location, row }
  } else if (kind === 'newModule') {
    editor.value = { kind: 'module', name: '', location: row.location }
  } else if (kind === 'newFlow') {
    editor.value = { kind: 'flow', name: '', location: row.location }
  } else if (kind === 'newCase') {
    emit('newCase', row.kind === 'flow' ? { ...row.location, flow_id: row.id } : row.location)
  } else if (kind === 'import' && row.flow) {
    emit('openFlow', row.flow, true)
  } else if (kind === 'copy') {
    openCopy(row)
  } else if (kind === 'delete') {
    void remove(row)
  } else if (kind === 'out') {
    void change('move', row, { ...row.location, flow_id: null })
  } else if (kind === 'export') {
    emit('export', { collection_id: row.id })
  } else if (kind === 'run') {
    emit('runProject', row.id, row.name)
  } else if (row.kind === 'project' && kind === 'configureDatabase') {
    emit('configureDatabase', { id: row.id, name: row.name })
  } else if (row.kind === 'project' && kind === 'openSql') {
    emit('openSql', { id: row.id, name: row.name })
  }
}

function clearHint() {
  if (expandTimer !== undefined) window.clearTimeout(expandTimer)
  expandTimer = undefined
  hover.value = undefined
}

function endDrag() {
  dragged.value = undefined
  clearHint()
}

onBeforeUnmount(endDrag)

function startDrag(event: DragEvent, row: Row) {
  if (!event.dataTransfer || locked.value || editor.value || !['case', 'flow'].includes(row.kind)) {
    event.preventDefault()
    return
  }
  endDrag()
  event.dataTransfer.setData(dragType, row.key)
  event.dataTransfer.effectAllowed = 'move'
  dragged.value = row
}

function landing(event: DragEvent, row: Row): { destination: TreeLocation; anchor?: TreeAnchor; side: Hint['side'] } | undefined {
  const source = dragged.value
  if (!source || source.key === row.key || locked.value) return
  const bounds = (event.currentTarget as HTMLElement).getBoundingClientRect()
  const fraction = (event.clientY - bounds.top) / bounds.height
  const side = fraction < .5 ? 'before' : 'after'
  if (row.kind === 'case' || row.kind === 'flow' && (source.kind === 'flow' || fraction <= .23 || fraction >= .77)) {
    if (source.kind === 'flow' && (row.location.flow_id || row.location.module_id === null)) return
    return { destination: row.location, anchor: { kind: row.kind, id: row.id, side, step_index: row.stepIndex }, side }
  }
  if (source.kind === 'flow' && row.kind !== 'module') return
  const destination = row.kind === 'flow' ? { ...row.location, flow_id: row.id } : row.location
  return { destination, side: 'inside' }
}

function over(event: DragEvent, row: Row) {
  const target = landing(event, row)
  if (!target || !event.dataTransfer) return
  event.preventDefault()
  event.dataTransfer.dropEffect = 'move'
  if (hover.value?.key === row.key && hover.value.side === target.side) return
  clearHint()
  hover.value = { key: row.key, side: target.side }
  if (target.side === 'inside' && collapsed[row.key]) {
    expandTimer = window.setTimeout(() => { if (hover.value?.key === row.key) collapsed[row.key] = false }, 450)
  }
}

function leave(event: DragEvent, row: Row) {
  if (hover.value?.key !== row.key) return
  if (event.relatedTarget instanceof Node && (event.currentTarget as HTMLElement).contains(event.relatedTarget)) return
  clearHint()
}

function drop(event: DragEvent, row: Row) {
  const source = dragged.value
  const target = landing(event, row)
  if (!source || !target || event.dataTransfer?.getData(dragType) !== source.key) {
    endDrag()
    return
  }
  event.preventDefault()
  endDrag()
  void change('move', source, target.destination, target.anchor)
}
</script>

<template>
  <aside class="sidebar wb-project-tree" aria-label="接口项目树">
    <div class="tree-header">
      <label class="search-box">
        <Search :size="14" aria-hidden="true" />
        <input v-model="search" class="input" type="search" placeholder="搜索项目、模块、流程或接口..." aria-label="搜索项目树">
      </label>
      <div class="wb-tree-legend">
        <span>项目 → 模块 → 流程目录 / 单接口</span>
        <button class="btn ghost xs" type="button" @click="toggleBranches">{{ anyCollapsed ? '全部展开' : '全部折叠' }}</button>
      </div>
    </div>

    <div class="tree-scroll" @keydown.esc="menu = undefined">
      <StatusMessage :message="error || notice" :tone="error ? 'error' : 'success'" />
      <div v-for="row in visibleRows" :key="row.key" class="wb-tree-node" :style="{ '--indent': row.depth + '' }">
        <div class="tree-node wb-tree-row"
          :class="[{ active: row.kind === 'case' && activeCase === row.id || row.kind === 'flow' && activeFlow === row.id,
                     'proj-row': row.kind === 'project', 'mod-row': row.kind === 'module',
                     'flow-dir-row': row.kind === 'flow', 'dragging': dragged?.key === row.key },
                   hover?.key === row.key ? 'wb-drop-' + hover.side : '']"
          :draggable="!locked && !editor && (row.kind === 'case' || row.kind === 'flow')"
          @dragstart="startDrag($event, row)" @dragend="endDrag" @dragover="over($event, row)"
          @dragleave="leave($event, row)" @drop="drop($event, row)"
          @contextmenu.prevent="row.kind !== 'unclassified' && openMenu($event, row, 'actions')">
          <button v-if="row.kind !== 'case'" class="wb-tree-chevron" type="button"
            :aria-label="(collapsed[row.key] ? '展开 ' : '折叠 ') + row.name"
            :aria-expanded="!collapsed[row.key]" @click="collapsed[row.key] = !collapsed[row.key]">
            <ChevronDown :size="13" class="chev" :class="{ shut: collapsed[row.key] }" />
          </button>
          <button type="button" class="wb-tree-title" :title="row.name" @click="activate(row)">
            <svg v-if="row.kind === 'project'" width="14" height="14" class="wb-project-icon"
              viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" aria-hidden="true">
              <path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/>
              <path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>
            </svg>
            <Folder v-else-if="row.kind === 'module' || row.kind === 'unclassified'" :size="13" class="wb-module-icon" aria-hidden="true" />
            <svg v-else-if="row.kind === 'flow'" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <rect width="7" height="7" x="3" y="3" rx="1.5"/><path d="M6.5 10v4a2 2 0 0 0 2 2h5.5"/><rect width="7" height="7" x="14" y="14" rx="1.5"/>
            </svg>
            <template v-else>
              <span v-if="row.stepIndex !== undefined" class="step-badge">{{ row.stepIndex + 1 }}</span>
              <span class="method" :class="'m-' + row.item?.request.method">{{ row.item?.request.method }}</span>
            </template>
            <span class="node-label">{{ row.name }}</span>
          </button>
          <span v-if="row.flow && row.kind === 'flow'" class="step-badge" :title="row.flow.steps.length + ' 个步骤'">{{ row.flow.steps.length }}步</span>
          <button v-if="row.kind === 'project' || row.kind === 'module'" class="scope-var-btn" type="button"
            :title="row.name + '变量池'" :aria-label="row.name + '变量池'" :disabled="locked"
            @click="emit('openPool', { scope_type: row.kind, scope_id: row.id })">{x}{{ row.variableCount ? ' ' + row.variableCount : '' }}</button>
          <button v-if="row.kind === 'project' || row.kind === 'module' || row.kind === 'flow'" class="tree-add-btn"
            type="button" :title="'添加到 ' + row.name" :aria-label="'添加到 ' + row.name" :disabled="locked"
            @click="openMenu($event, row, 'add')">+</button>
          <span v-if="row.kind === 'case'" class="node-ops">
            <button class="icon-btn xs" type="button" :disabled="locked" :aria-label="'复制 ' + row.name" @click="openCopy(row)">⧉</button>
            <button v-if="row.stepIndex === undefined" class="icon-btn xs" type="button" :disabled="locked" :aria-label="'重命名 ' + row.name"
              @click="editor = { kind: 'case', location: row.location, name: row.name, row }">✎</button>
            <button class="icon-btn xs" type="button" :disabled="locked" :aria-label="'删除 ' + row.name" @click="remove(row)">✕</button>
          </span>
          <button v-else-if="row.kind !== 'unclassified'" class="wb-tree-keyboard-menu icon-btn xs" type="button" :disabled="locked"
            :aria-label="row.name + '的更多操作'" @click="openMenu($event, row, 'actions')">⋯</button>
        </div>
      </div>
      <div v-if="!visibleRows.length" class="empty-state">
        <strong>未匹配到项目或接口</strong><p>可清空搜索词或点击右上角新建项目</p>
      </div>
    </div>
    <div class="tree-hint">拖动右侧分隔条调宽（双击复位）· 点 <strong>{x}</strong> 配变量池 · 点 <strong>+</strong> 建接口/流程 · 支持拖拽与复制</div>

    <div v-if="editor" class="modal-bg open" @click.self="!locked && (editor = undefined)">
      <form class="modal sm" role="dialog" aria-modal="true" aria-label="编辑项目树节点" @submit.prevent="saveEditor">
        <div class="modal-head">
          <h2>{{ editor.row ? '重命名' : ({ project: '新建项目（集合）', module: '新建模块', flow: '新建业务流程目录', case: '新建接口' })[editor.kind] }}</h2>
          <button class="icon-btn" type="button" aria-label="关闭" :disabled="locked" @click="editor = undefined">✕</button>
        </div>
        <div class="modal-body">
          <label class="field">名称
            <input class="input" v-model="editor.name" maxlength="80" required placeholder="请输入名称" :disabled="locked">
          </label>
          <StatusMessage :message="error" />
        </div>
        <div class="modal-foot">
          <button class="btn secondary sm" type="button" :disabled="locked" @click="editor = undefined">取消</button>
          <button class="btn primary sm" type="submit" :disabled="locked || !editor.name.trim()">确定</button>
        </div>
      </form>
    </div>

    <div v-if="menu" class="wb-menu-backdrop" @click.self="menu = undefined" @contextmenu.prevent="menu = undefined">
      <div class="wb-node-menu" role="group" aria-label="节点操作" :style="{ left: menu.x + 'px', top: menu.y + 'px' }">
        <template v-if="menu.mode === 'add'">
          <template v-if="menu.row.kind === 'project'">
            <button type="button" @click="action('newModule')">＋ 新建功能模块</button>
            <button type="button" @click="action('configureDatabase')">配置数据库</button>
            <button type="button" @click="action('openSql')">SQL 执行器</button>
          </template>
          <template v-else-if="menu.row.kind === 'module'">
            <button type="button" @click="action('newCase')">＋ 新建单接口</button>
            <button type="button" class="wb-menu-flow" @click="action('newFlow')">⚡ 新建业务流程目录</button>
          </template>
          <template v-else>
            <button type="button" @click="action('newCase')">＋ 在流程内新建步骤</button>
            <button type="button" class="wb-menu-flow" @click="action('import')">⇢ 引入已有接口为步骤</button>
          </template>
        </template>
        <template v-else>
          <button v-if="menu.row.kind === 'project'" type="button" @click="action('run')">▶ 批量执行项目</button>
          <button v-if="menu.row.kind === 'project'" type="button" @click="action('export')">↓ 导出 Pytest</button>
          <button v-if="menu.row.kind === 'project'" type="button" @click="action('configureDatabase')">配置数据库</button>
          <button v-if="menu.row.kind === 'project'" type="button" @click="action('openSql')">SQL 执行器</button>
          <button v-if="menu.row.kind === 'case' || menu.row.kind === 'flow'" type="button" @click="action('copy')">⧉ 复制到其他项目/模块…</button>
          <button v-if="menu.row.stepIndex !== undefined" type="button" @click="action('out')">↖ 移出业务流程</button>
          <button type="button" @click="action('rename')">✎ 重命名</button>
          <button type="button" class="api-danger" @click="action('delete')">✕ 删除</button>
        </template>
      </div>
    </div>

    <div v-if="copyFrom" class="wb-modal-bg" @click.self="copyFrom = undefined">
      <form class="wb-modal wb-compact-modal" role="dialog" aria-modal="true" aria-label="复制到其他位置"
        @submit.prevent="copyFrom && change('copy', copyFrom, copyTo)">
        <div class="wb-modal-head">
          <h2>复制「{{ copyFrom.name }}」到其他位置</h2>
          <button class="icon-btn" type="button" aria-label="关闭" :disabled="locked" @click="copyFrom = undefined">✕</button>
        </div>
        <div class="wb-modal-body api-stack">
          <StatusMessage :message="error" />
          <label class="field">目标项目（集合）
            <select class="select" v-model="copyTo.project_id" @change="copyTo.module_id = null; copyTo.flow_id = null">
              <option v-if="copyFrom.kind !== 'flow'" :value="null">未归类</option>
              <option v-for="project in library.collections" :key="project.id" :value="project.id">{{ project.name }}</option>
            </select>
          </label>
          <label v-if="copyTo.project_id !== null" class="field">目标模块
            <select class="select" v-model="copyTo.module_id" @change="copyTo.flow_id = null">
              <option :value="null">{{ copyFrom.kind === 'flow' ? '请选择模块' : '直接放在项目下' }}</option>
              <option v-for="module in copyModules" :key="module.id" :value="module.id">{{ module.name }}</option>
            </select>
          </label>
          <label v-if="copyFrom.kind === 'case' && copyFlows.length" class="field">放入位置（可选直接放入流程目录）
            <select class="select" v-model="copyTo.flow_id">
              <option :value="null">直接放在所选模块下</option>
              <option v-for="flow in copyFlows" :key="flow.id" :value="flow.id">流程目录：{{ flow.name }}</option>
            </select>
          </label>
        </div>
        <div class="wb-modal-foot">
          <button class="btn secondary sm" type="button" :disabled="locked" @click="copyFrom = undefined">取消</button>
          <button class="btn primary sm" type="submit" :disabled="locked || copyFrom.kind === 'flow' && copyTo.module_id === null">确认复制</button>
        </div>
      </form>
    </div>
  </aside>
</template>
