<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowReactive, shallowRef, watch, type ComponentPublicInstance } from 'vue'
import { X } from '@lucide/vue'
import { useRouter } from 'vue-router'
import { account, ApiError, describeError } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'
import ApiAiWorkbench from './ApiAiWorkbench.vue'
import ApiBugDialog from './ApiBugDialog.vue'
import ApiCaseLibrary from './ApiCaseLibrary.vue'
import ApiImportPanel from './ApiImportPanel.vue'
import ApiJobsPanel from './ApiJobsPanel.vue'
import ApiLibraryPanel from './ApiLibraryPanel.vue'
import ApiLoopResults from './ApiLoopResults.vue'
import ApiProjectDatabaseDialog from './ApiProjectDatabaseDialog.vue'
import ApiSqlKnowledgeDialog from './ApiSqlKnowledgeDialog.vue'
import ApiProjectSqlPanel from './ApiProjectSqlPanel.vue'
import ApiSqlFloatingWindow from './ApiSqlFloatingWindow.vue'
import ApiRequestEditor from './ApiRequestEditor.vue'
import ApiResponseView from './ApiResponseView.vue'
import ApiScenarioEditor from './ApiScenarioEditor.vue'
import ApiSplitPane from './ApiSplitPane.vue'
import ApiVariableCenter from './ApiVariableCenter.vue'
import ApiWorkspacePanel from './ApiWorkspacePanel.vue'
import { provideApiConfirmation } from './apiConfirmation'
import {
  apiRead, apiWrite, datasetModes, datasetsFor, defaultJobTimeoutSeconds, downloadFile, httpExecutionBrowserWait, readHeaderPool, readPool,
  type ApiCase, type BugSource, type Collection, type DataRow, type DatasetReadMode, type ImportDraft, type Job, type JsonScalar,
  type Library, type LiveExtraction, type Method, type PoolHeader, type PoolVariable, type ProjectDatabase, type RunRecord, type Scenario,
  type Scope, type TreeLocation, type Workspace, type WorkspaceRequest,
} from './apiWorkspace'
import './apiWorkbench.css'
import './apiWorkbenchPrototype.css'
import './apiSqlWorkbench.css'

type SendMode = 'target' | 'local' | 'public'
type ObservedResponse = { status_code: number | null; body: string }
type Editor = { readRequest: () => WorkspaceRequest; readVariables: () => DataRow }
type Tree = { openNewProject: () => void }
type ToastItem = { id: number; tone: 'success' | 'info' | 'warn' | 'danger'; text: string }
type Tab = {
  key: number; title: string; caseId?: number; collectionId: number | null; folderId: number | null
  flowId?: number | null; step?: { flowId: number; index: number }; initialRequest: WorkspaceRequest; method: Method
  analysis?: ImportDraft['analysis']; initialNotice?: string; latestRun?: RunRecord; dirty: boolean
  loopId?: number; loopTotal?: number; resultMode?: 'single' | 'loop'
}

const globalScope: Scope = { scope_type: 'global', scope_id: null }
const ruleLabels: Record<string, string> = {
  mobile_cn: '大陆随机手机号',
  mobile_tw: '台湾测试手机号',
  name_zh: '随机中文姓名',
  email: '随机测试邮箱',
  integer: '范围随机整数',
  uuid: '随机 UUID',
  timestamp: '毫秒时间戳',
}
const router = useRouter()
const { current: confirmation, answer, confirm } = provideApiConfirmation()
const view = ref<'workbench' | 'jobs' | 'hub'>('workbench')
const databaseDialog = shallowRef<Collection>()
const sqlProject = shallowRef<Collection>()
const sqlKnowledge = shallowRef<{ project: Collection; connection: ProjectDatabase; table?: string }>()
const sqlWindowMode = ref<'open' | 'minimized' | 'closed'>('closed')
const databaseRevision = ref(0)
const hubTab = ref<'import' | 'runs' | 'bugs'>('import')
const library = shallowRef<Library>({
  collections: [], folders: [], environments: [], datasets: [], variables: [], targets: [],
  public_read_enabled: false, local_send_enabled: false,
})
const workspace = shallowRef<Workspace>({ cases: [], scenarios: [], runs: [] })
const tree = ref<Tree>()
const tabs = shallowRef<Tab[]>([])
const activeKey = ref<number>()
const activeFlowId = ref<number>()
const openFlows = ref<number[]>([])
const flowTickets = ref<Record<number, number>>({})
const editors = new Map<number, Editor>()
const sessionVars = shallowRef<DataRow>({})
const live = shallowRef<LiveExtraction[]>([])
const poolScope = shallowRef<Scope>()
const poolTab = ref<'fixed' | 'headers'>('fixed')
const scopedVariables = shallowRef<PoolVariable[]>([])
const scopedHeaders = shallowRef<PoolHeader[]>([])
const globalCount = ref(0)
const aiSource = shallowRef<ImportDraft>()
const aiObserved = shallowRef<ObservedResponse | null>(null)
const aiLocation = ref({ collection_id: null as number | null, folder_id: null as number | null })
const aiMode = ref<'document' | 'requirement'>('document')
const aiOpen = ref(false)
const envOpen = ref(false)
const historyFocus = ref<number>()
const environmentId = ref<number | null>(null)
const busy = ref(false)
const sending = ref<number>()
const loading = ref(true)
const loadError = ref('')
const toasts = ref<ToastItem[]>([])
const projectBatch = shallowRef<{ id: number; label: string }>()
const attach = shallowRef<{ tab?: Tab; items: ApiCase[] }>()
const attachFlowId = ref<number | null>(null)
const bugSource = shallowRef<BugSource>()
const loopTab = shallowRef<Tab>()
const loopMode = ref<'count' | 'csv'>('count')
const loopRounds = ref(3)
const loopDatasetId = ref<number | null>(null)
const loopReadMode = ref<DatasetReadMode | null>(null)
const stacked = ref(false)
let tabKey = 0
let toastKey = 0
let loadVersion = 0
let poolVersion = 0

const activeTab = computed(() => tabs.value.find(tab => tab.key === activeKey.value))
const flowTabs = computed(() => openFlows.value.flatMap(id => {
  const flow = workspace.value.scenarios.find(item => item.id === id)
  return flow ? [flow] : []
}))
const activeFlow = computed(() => workspace.value.scenarios.find(flow => flow.id === activeFlowId.value))
const currentEnvironment = computed(() => library.value.environments.find(item => item.id === environmentId.value))
const environmentTarget = computed(() => library.value.targets.find(target => target.id === currentEnvironment.value?.target_id))
const ready = computed(() => !loading.value && !loadError.value)
const loopDatasets = computed(() => datasetsFor(library.value.datasets, loopTab.value?.collectionId ?? null, loopTab.value?.folderId ?? null))
const activeScope = computed(() => scopeForTab(activeTab.value))
const activeScopeKey = computed(() => activeScope.value.scope_type + ':' + activeScope.value.scope_id)
const activeCsvColumns = computed(() => [...new Set(datasetsFor(
  library.value.datasets, activeTab.value?.collectionId ?? null, activeTab.value?.folderId ?? null,
).flatMap(item => item.columns))])
const activeChainVariables = computed(() => {
  const tab = activeTab.value
  if (!tab?.step) return []
  const flow = workspace.value.scenarios.find(item => item.id === tab.step?.flowId)
  if (!flow) return []
  const names = new Set<string>()
  for (const step of flow.steps.slice(0, tab.step.index)) {
    if (step.enabled === false) continue
    for (const name of Object.keys(step.extract ?? {})) names.add(name)
    for (const name of Object.keys(step.extract_headers ?? {})) names.add(name)
    for (const rule of step.extraction_rules ?? []) names.add(rule.name)
    const api = workspace.value.cases.find(item => item.id === step.case_id)
    for (const rule of api?.request.extract ?? []) names.add(rule.name)
  }
  return [...names]
})
const variableNames = computed(() => [...new Set([
  ...Object.keys(sessionVars.value),
  ...scopedVariables.value.map(item => item.name),
  ...(currentEnvironment.value?.variables.map(item => item.name) ?? []),
  ...activeChainVariables.value,
  ...activeCsvColumns.value,
])])
const resolvedVars = computed(() => {
  const results: Record<string, string> = Object.create(null)
  for (const item of currentEnvironment.value?.variables ?? []) results[item.name] = item.secret ? '••••' : String(item.value ?? '')
  for (const item of scopedVariables.value) {
    if (item.secret) results[item.name] = '••••'
    else if (item.source_type === 'fixed') results[item.name] = String(item.value ?? '')
    else results[item.name] = item.description.trim() || (item.rule ? ruleLabels[item.rule.kind] : '') || '动态生成'
  }
  for (const [key, value] of Object.entries(sessionVars.value)) results[key] = String(value ?? '')
  return results
})

function scopeForTab(tab?: Tab): Scope {
  const saved = workspace.value.cases.find(item => item.id === tab?.caseId)
  if (saved && saved.collection_id === tab?.collectionId && saved.folder_id === tab.folderId) {
    return { scope_type: 'api', scope_id: saved.id }
  }
  if (tab?.folderId) return { scope_type: 'module', scope_id: tab.folderId }
  if (tab?.collectionId) return { scope_type: 'project', scope_id: tab.collectionId }
  return globalScope
}

function headerScopeForTab(tab?: Tab): Scope {
  if (tab?.folderId) return { scope_type: 'module', scope_id: tab.folderId }
  if (tab?.collectionId) return { scope_type: 'project', scope_id: tab.collectionId }
  return globalScope
}

function openPool(scope: Scope, initialTab: 'fixed' | 'headers' = 'fixed') {
  poolTab.value = initialTab
  poolScope.value = scope
}

function openProjectSql(project: Collection) {
  databaseDialog.value = undefined
  sqlProject.value = project
  sqlWindowMode.value = 'open'
}

function openSqlKnowledge(connection: ProjectDatabase, table?: string) {
  if (sqlProject.value) sqlKnowledge.value = { project: sqlProject.value, connection, table }
}

async function refreshPool(includeGlobal = false) {
  const version = ++poolVersion
  try {
    const scope = activeScope.value
    const current = readPool(scope)
    const [pool, headers, global] = await Promise.all([
      current,
      readHeaderPool(scope),
      includeGlobal ? scope.scope_type === 'global' ? current : readPool(globalScope) : null,
    ])
    if (global) globalCount.value = global.items.length
    if (version === poolVersion) {
      scopedVariables.value = pool.effective
      scopedHeaders.value = headers.effective
    }
  } catch (error) {
    if (version === poolVersion) pushToast(explain(error), 'warn')
  }
}

function pushToast(text: string, tone: ToastItem['tone'] = 'info') {
  const id = ++toastKey
  toasts.value = [...toasts.value, { id, tone, text }]
  window.setTimeout(() => { toasts.value = toasts.value.filter(item => item.id !== id) }, tone === 'danger' ? 8000 : 4000)
}

function explain(error: unknown) {
  if (error instanceof ApiError && error.status === 401) {
    account.value = null
    void router.replace('/login')
  }
  return error instanceof ApiError ? describeError(error) : error instanceof Error ? error.message : describeError(error)
}

function updateTabLocation(tab: Tab, saved: ApiCase) {
  tab.collectionId = saved.collection_id
  tab.folderId = saved.folder_id
  tab.flowId = saved.flow_id
}

function syncStep(tab: Tab, flows: Scenario[]) {
  const flow = flows.find(item => item.id === (tab.step?.flowId ?? tab.flowId))
  if (!flow) {
    tab.step = undefined
    return
  }
  const matching = tab.step ? flow.steps[tab.step.index]?.case_id === tab.caseId : false
  const index = matching ? tab.step!.index : flow.steps.findIndex(step => step.case_id === tab.caseId)
  tab.step = index >= 0 ? { flowId: flow.id, index } : undefined
}

async function refresh() {
  const version = ++loadVersion
  try {
    const [treeData, items] = await Promise.all([apiRead<Library>('/library'), apiRead<Workspace>('/workspace')])
    if (version !== loadVersion) return
    const previous = workspace.value
    library.value = treeData
    workspace.value = items
    if (!treeData.environments.some(item => item.id === environmentId.value && item.authorized)) environmentId.value = null
    for (const tab of tabs.value) {
      const oldCase = previous.cases.find(item => item.id === tab.caseId)
      const newCaseRecord = items.cases.find(item => item.id === tab.caseId)
      if (oldCase && newCaseRecord) {
        if (oldCase.collection_id !== newCaseRecord.collection_id || oldCase.folder_id !== newCaseRecord.folder_id ||
          oldCase.flow_id !== newCaseRecord.flow_id) updateTabLocation(tab, newCaseRecord)
        if (!tab.dirty && oldCase.name !== newCaseRecord.name) tab.title = newCaseRecord.name
      } else if (tab.caseId !== undefined && !newCaseRecord) {
        tab.caseId = undefined
        tab.flowId = null
        tab.dirty = true
      }
      if (tab.collectionId !== null && !treeData.collections.some(item => item.id === tab.collectionId)) tab.collectionId = null
      if (tab.folderId !== null && !treeData.folders.some(item => item.id === tab.folderId)) tab.folderId = null
      syncStep(tab, items.scenarios)
    }
    openFlows.value = openFlows.value.filter(id => items.scenarios.some(flow => flow.id === id))
    if (activeFlowId.value !== undefined && !openFlows.value.includes(activeFlowId.value)) activeFlowId.value = undefined
    if (!activeTab.value && activeFlowId.value === undefined) {
      if (tabs.value[0]) activate(tabs.value[0])
      else if (items.cases[0]) selectCase(items.cases[0])
      else if (loading.value) newCase()
    }
    loadError.value = ''
    void refreshPool(true)
  } catch (error) {
    if (version === loadVersion) {
      if (ready.value) pushToast(explain(error), 'warn')
      else loadError.value = explain(error)
    }
  } finally {
    if (version === loadVersion) loading.value = false
  }
}

function activate(tab: Tab) {
  activeKey.value = tab.key
  activeFlowId.value = undefined
  view.value = 'workbench'
}

function makeTab(settings: Omit<Tab, 'key' | 'method'>) {
  const tab = shallowReactive<Tab>({ ...settings, key: ++tabKey, method: settings.initialRequest.method })
  tabs.value = [...tabs.value, tab]
  activate(tab)
}

function newCase(location?: TreeLocation) {
  makeTab({
    title: '', collectionId: location?.project_id ?? null, folderId: location?.module_id ?? null,
    flowId: location?.flow_id ?? null,
    initialRequest: { target_id: 'unconfigured', method: 'GET', path: '', query: [], headers: [], json_body: null, assertions: [] },
    dirty: false,
  })
}

function selectCase(item: ApiCase, flow?: Scenario, index?: number) {
  aiOpen.value = false
  const opened = tabs.value.find(tab => tab.caseId === item.id)
  const step = flow && index !== undefined ? { flowId: flow.id, index } : undefined
  if (opened) {
    opened.step = step
    syncStep(opened, workspace.value.scenarios)
    activate(opened)
    return
  }
  makeTab({
    title: item.name, caseId: item.id, collectionId: item.collection_id, folderId: item.folder_id, flowId: item.flow_id,
    initialRequest: item.request, analysis: item.analysis, step, dirty: false,
  })
  if (activeTab.value) syncStep(activeTab.value, workspace.value.scenarios)
}

function rememberFlow(flow: Scenario) {
  const prior = workspace.value.scenarios
  workspace.value = { ...workspace.value, scenarios: prior.some(item => item.id === flow.id)
    ? prior.map(item => item.id === flow.id ? flow : item) : [...prior, flow] }
  for (const tab of tabs.value) syncStep(tab, workspace.value.scenarios)
}

function openFlow(flow: Scenario, importSteps = false) {
  rememberFlow(flow)
  if (!openFlows.value.includes(flow.id)) openFlows.value = [...openFlows.value, flow.id]
  if (importSteps) flowTickets.value[flow.id] = (flowTickets.value[flow.id] ?? 0) + 1
  activeFlowId.value = flow.id
  view.value = 'workbench'
}

function stepLabel(tab: Tab) {
  const flow = workspace.value.scenarios.find(item => item.id === tab.step?.flowId)
  return flow && tab.step ? flow.name + ' · Step ' + (tab.step.index + 1) : undefined
}

function returnToFlow(tab: Tab) {
  const flow = workspace.value.scenarios.find(item => item.id === tab.step?.flowId)
  if (flow) openFlow(flow)
}

function openImport(draft: ImportDraft) {
  const location = aiOpen.value ? aiLocation.value : { collection_id: activeTab.value?.collectionId, folder_id: activeTab.value?.folderId }
  aiOpen.value = false
  makeTab({
    title: draft.name, collectionId: location.collection_id ?? null, folderId: location.folder_id ?? null,
    initialRequest: draft.request, analysis: draft.analysis, dirty: true,
    initialNotice: ['已填入调试区，可继续修改。', ...draft.warnings].join(' '),
  })
}

async function closeTab(tab: Tab, confirmChanges = true) {
  if (confirmChanges && tab.dirty && !await confirm('关闭「' + (tab.title.trim() || '未命名接口') + '」并放弃未保存的修改？')) return
  const index = tabs.value.indexOf(tab)
  tabs.value = tabs.value.filter(item => item.key !== tab.key)
  if (activeKey.value !== tab.key) return
  activeKey.value = tabs.value[Math.max(0, index - 1)]?.key
  if (activeKey.value === undefined && activeFlowId.value === undefined) activeFlowId.value = openFlows.value[0]
}

function closeFlow(flow: Scenario) {
  openFlows.value = openFlows.value.filter(id => id !== flow.id)
  if (activeFlowId.value === flow.id) activeFlowId.value = activeTab.value ? undefined : openFlows.value[0]
  delete flowTickets.value[flow.id]
}

function bindEditor(key: number, element: Element | ComponentPublicInstance | null) {
  if (element === null) editors.delete(key)
  else editors.set(key, element as unknown as Editor)
}

function readEditor(tab: Tab) {
  const editor = editors.get(tab.key)
  if (!editor) throw new Error('请求编辑器尚未加载。')
  return editor
}

function setProject(tab: Tab, value: number | null) {
  if (tab.collectionId !== value) tab.dirty = true
  tab.collectionId = value
}

function setModule(tab: Tab, value: number | null) {
  if (tab.folderId !== value) tab.dirty = true
  tab.folderId = value
}

function showLive(values: LiveExtraction[]) {
  const entries = new Map([...live.value].reverse().map(item => [liveKey(item), item]))
  for (const item of values) {
    const key = liveKey(item)
    entries.delete(key)
    entries.set(key, item)
  }
  live.value = [...entries.values()].slice(-120).reverse()
}

function liveKey(item: LiveExtraction) {
  return [item.collection_id, item.folder_id, item.scenario_id, item.case_id, item.step, item.origin, item.name].join('|')
}

function remember(run: RunRecord, step?: Tab['step']) {
  showLive((run.live_extractions ?? []).map(item => step ? { ...item, scenario_id: step.flowId, step: step.index + 1 } : item))
  const historyRow = { ...run, live_extractions: [] }
  workspace.value = { ...workspace.value, runs: [historyRow, ...workspace.value.runs.filter(item => item.id !== run.id)].slice(0, 30) }
  historyFocus.value = run.id
}

function rememberCases(saved: ApiCase[]) {
  const ids = new Set(saved.map(item => item.id))
  workspace.value = { ...workspace.value, cases: [...saved, ...workspace.value.cases.filter(item => !ids.has(item.id))] }
}

function applyOverride(name: string, value: JsonScalar) {
  if (!Object.hasOwn(sessionVars.value, name) && Object.keys(sessionVars.value).length >= 24) {
    pushToast('最多可保留 24 项临时覆写。', 'warn')
    return
  }
  sessionVars.value = { ...sessionVars.value, [name]: value }
}

function removeOverride(name: string) {
  const next = { ...sessionVars.value }
  delete next[name]
  sessionVars.value = next
}

async function perform(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  try { await action() }
  catch (error) { pushToast(explain(error), 'danger') }
  finally { busy.value = false }
}

function requestVariables(tab: Tab, config: WorkspaceRequest, editor: Editor) {
  const origin = config.origin ?? environmentTarget.value?.origin ??
    library.value.targets.find(item => item.id === config.target_id)?.origin
  const referenced = new Set([...JSON.stringify(config).matchAll(/\{\{([A-Za-z_][A-Za-z0-9_]{0,31})\}\}/g)].map(match => match[1]))
  const variables: DataRow = Object.create(null)
  for (const item of [...live.value].reverse()) {
    if (!origin || item.origin !== origin || item.secret || !referenced.has(item.name)) continue
    const sameCase = tab.caseId !== undefined && item.case_id === tab.caseId &&
      item.collection_id === tab.collectionId && item.folder_id === tab.folderId
    const upstream = tab.step && item.scenario_id === tab.step.flowId && item.step <= tab.step.index
    if (sameCase || upstream) variables[item.name] = item.value
  }
  return { ...variables, ...sessionVars.value, ...editor.readVariables() }
}

async function send(tab: Tab, mode: SendMode) {
  await perform(async () => {
    sending.value = tab.key
    tab.resultMode = 'single'
    try {
      const editor = readEditor(tab)
      const request = editor.readRequest()
      const saved = workspace.value.cases.find(item => item.id === tab.caseId)
      const sameLocation = saved?.collection_id === tab.collectionId && saved?.folder_id === tab.folderId
      const run = await apiWrite<RunRecord>('/debug', 'POST', {
        request, case_id: sameLocation ? tab.caseId : undefined,
        collection_id: tab.collectionId, folder_id: tab.folderId, environment_id: environmentId.value,
        variables: mode === 'public' ? {} : requestVariables(tab, request, editor),
        local_send: mode === 'local', public_read: mode === 'public',
      }, httpExecutionBrowserWait(request.timeout_ms))
      tab.latestRun = run
      remember(run, tab.step)
      const outcome = run.steps[0]?.result
      if (outcome?.status === 'error') pushToast(outcome.error || '请求执行异常。', 'danger')
      else if (outcome?.status === 'failed') pushToast('HTTP ' + (outcome.status_code ?? '—') + ' · 断言未通过。', 'warn')
      else pushToast('已收到响应 · HTTP ' + (outcome?.status_code ?? '—'), 'success')
      if (tab.caseId !== undefined) void refresh()
    } finally { sending.value = undefined }
  })
}

async function persistCase(tab: Tab) {
  const request = readEditor(tab).readRequest()
  const id = tab.caseId
  const item = await apiWrite<ApiCase>(id === undefined ? '/cases' : '/cases/' + id, id === undefined ? 'POST' : 'PUT', {
    name: tab.title.trim() || (request.method + ' ' + request.path).slice(0, 80),
    request, collection_id: tab.collectionId, folder_id: tab.folderId, flow_id: tab.flowId ?? null, analysis: tab.analysis ?? null,
  })
  rememberCases([item])
  tab.caseId = item.id
  tab.title = item.name
  updateTabLocation(tab, item)
  tab.dirty = false
  if (item.flow_id) await refresh()
  return item
}

function save(tab: Tab) {
  return perform(async () => {
    const saved = await persistCase(tab)
    pushToast('已保存接口「' + saved.name + '」。', 'success')
  })
}

function duplicateTab(tab: Tab) {
  void perform(async () => {
    const config = readEditor(tab).readRequest()
    makeTab({
      title: ((tab.title.trim() || config.path) + '（副本）').slice(0, 80),
      collectionId: tab.collectionId, folderId: tab.folderId, initialRequest: config, analysis: tab.analysis, dirty: true,
    })
  })
}

async function deleteCaseById(caseId: number, title: string) {
  if (!await confirm('删除接口「' + title + '」？')) return
  void perform(async () => {
    await apiWrite<void>('/cases/' + caseId, 'DELETE')
    for (const tab of tabs.value.filter(item => item.caseId === caseId)) closeTab(tab, false)
    await refresh()
    pushToast('已删除接口「' + title + '」。')
  })
}

function chooseFlow(tab?: Tab, items: ApiCase[] = []) {
  const flows = workspace.value.scenarios
  const flow = flows.find(item => item.id === tab?.step?.flowId) ??
    flows.find(item => item.folder_id === (tab?.folderId ?? items[0]?.folder_id) && item.folder_id != null) ?? flows[0]
  attachFlowId.value = flow?.id ?? null
  attach.value = { tab, items }
  aiOpen.value = false
}

function attachCases() {
  const selection = attach.value
  const flowId = attachFlowId.value
  if (!selection || flowId === null) return
  void perform(async () => {
    const saved = selection.tab && (workspace.value.cases.find(item => item.id === selection.tab?.caseId && !selection.tab.dirty) ||
      await persistCase(selection.tab))
    const ids = saved ? [saved.id] : selection.items.map(item => item.id)
    const input = { flow_id: flowId, case_ids: ids }
    type Result = { requires_confirmation: boolean; missing_variables?: string[]; flow?: Scenario }
    let result = await apiWrite<Result>('/tree/flow-import', 'POST', input)
    if (result.requires_confirmation) {
      if (!await confirm('目标模块缺少变量 ' + (result.missing_variables ?? []).join('、') + '。继续引入？')) return
      result = await apiWrite<Result>('/tree/flow-import', 'POST', { ...input, confirm_missing: true })
    }
    attach.value = undefined
    if (result.flow) openFlow(result.flow)
    await refresh()
    pushToast('已引入 ' + ids.length + ' 个接口步骤。', 'success')
  })
}

function openLoop(tab: Tab) {
  loopMode.value = 'count'
  loopRounds.value = 3
  loopDatasetId.value = null
  loopReadMode.value = null
  loopTab.value = tab
}

function runLoop() {
  const tab = loopTab.value
  if (!tab) return
  void perform(async () => {
    const rounds = Number(loopRounds.value)
    if (!Number.isSafeInteger(rounds) || rounds < 1 || rounds > 100) throw new Error('轮数需在 1 至 100 之间。')
    const dataset = loopMode.value === 'csv' ? loopDatasets.value.find(item => item.id === loopDatasetId.value) : undefined
    if (loopMode.value === 'csv' && !dataset) throw new Error('请选择当前作用域的 CSV 数据集。')
    const saved = workspace.value.cases.find(item => item.id === tab.caseId && !tab.dirty) || await persistCase(tab)
    const job = await apiWrite<Job>('/jobs', 'POST', {
      name: saved.name, case_ids: [saved.id], environment_id: environmentId.value,
      repeat: rounds, dataset_id: dataset?.id ?? null, read_mode: dataset ? loopReadMode.value : null,
      timeout_seconds: defaultJobTimeoutSeconds, loop: true, failure_policy: 'continue',
    })
    tab.loopId = job.id
    tab.loopTotal = job.total
    tab.resultMode = 'loop'
    loopTab.value = undefined
  })
}

function changeLoopDataset() {
  const item = loopDatasets.value.find(dataset => dataset.id === loopDatasetId.value)
  if (item) loopRounds.value = Math.min(item.row_count, 100)
}

function exportCase(scope: { case_id: number } | { collection_id: number }) {
  return perform(async () => {
    const file = await apiWrite<{ filename: string; source: string }>('/exports/pytest', 'POST', scope)
    downloadFile(file.filename, file.source, 'text/x-python')
    pushToast('已导出 ' + file.filename, 'success')
  })
}

function draftBugFromTab(tab: Tab) {
  const run = tab.latestRun
  const step = run?.steps[0]
  if (!run || step?.result.status !== 'failed' || step.result.status_code === null) return
  bugSource.value = { kind: 'run', source_id: run.id, step_number: 1, name: tab.title || step.name, result: step.result }
}

function runProject(id: number, label: string) {
  projectBatch.value = { id, label }
  view.value = 'jobs'
}

function chooseEnvironment(event: Event) {
  const select = event.target as HTMLSelectElement
  const choice = select.value
  if (choice === 'manage') envOpen.value = true
  else if (choice === 'reports') {
    projectBatch.value = undefined
    view.value = 'jobs'
  } else if (choice === 'records') {
    view.value = 'hub'
    hubTab.value = 'import'
  } else {
    environmentId.value = choice ? Number(choice) : null
    return
  }
  select.value = String(environmentId.value ?? '')
}

function analyzeImport(draft: ImportDraft) {
  aiLocation.value = { collection_id: activeTab.value?.collectionId ?? null, folder_id: activeTab.value?.folderId ?? null }
  aiSource.value = draft
  aiObserved.value = null
  aiMode.value = 'requirement'
  aiOpen.value = true
}

function openAi(mode: 'document' | 'requirement', tab = activeFlowId.value === undefined ? activeTab.value : undefined) {
  aiSource.value = undefined
  aiObserved.value = null
  const flow = activeFlow.value
  aiLocation.value = { collection_id: tab?.collectionId ?? flow?.collection_id ?? null, folder_id: tab?.folderId ?? flow?.folder_id ?? null }
  if (tab) {
    try {
      const request = readEditor(tab).readRequest()
      const observed = tab.latestRun?.steps[0]?.result
      aiObserved.value = observed && (observed.status_code !== null || observed.body)
        ? { status_code: observed.status_code, body: observed.body.slice(0, 4000) } : null
      aiSource.value = {
        name: tab.title.trim() || request.method + ' ' + request.path,
        request, analysis: tab.analysis ?? { source: 'observed', status_codes: observed?.status_code ? [observed.status_code] : [] },
        warnings: [],
      }
    } catch (error) {
      if (mode === 'requirement' && tab.dirty) pushToast(explain(error), 'warn')
    }
  }
  aiMode.value = mode
  aiOpen.value = true
}

function locate(item: LiveExtraction) {
  const source = workspace.value.cases.find(entry => entry.id === item.case_id)
  if (!source) return
  const flow = workspace.value.scenarios.find(entry => entry.id === item.scenario_id)
  const index = flow?.steps[item.step - 1]?.case_id === source.id ? item.step - 1 :
    flow?.steps.findIndex(step => step.case_id === source.id)
  selectCase(source, flow, index !== undefined && index >= 0 ? index : undefined)
  poolScope.value = undefined
}

function changeLayout() {
  stacked.value = !stacked.value
  try { localStorage.setItem('testfusion.api-workbench.request-stacked', String(stacked.value)) } catch { /* preference is optional */ }
}

function onKeyDown(event: KeyboardEvent) {
  if (event.key !== 'Escape') return
  if (confirmation.value) { answer(false); return }
  if (busy.value) return
  if (aiOpen.value) aiOpen.value = false
  else if (poolScope.value) poolScope.value = undefined
  else if (envOpen.value) envOpen.value = false
  else if (bugSource.value) bugSource.value = undefined
  else if (attach.value) attach.value = undefined
  else if (loopTab.value) loopTab.value = undefined
}

watch(activeScopeKey, () => {
  scopedVariables.value = []
  scopedHeaders.value = []
  if (!loading.value) void refreshPool()
})
onMounted(() => {
  try { stacked.value = localStorage.getItem('testfusion.api-workbench.request-stacked') === 'true' } catch { /* preference is optional */ }
  void refresh()
  window.addEventListener('keydown', onKeyDown)
})
onUnmounted(() => { window.removeEventListener('keydown', onKeyDown) })
</script>

<template>
  <section class="api-workbench app-wrap" aria-label="接口测试工作台">
    <header class="topbar">
      <RouterLink class="brand" to="/dashboard" title="返回平台工作台">
        <div class="brand-logo" aria-hidden="true">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
            <polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/>
          </svg>
        </div>
        <div>
          <h1 class="brand-title">TestFusion-AI · 接口测试工作台</h1>
          <p class="brand-sub">四层作用域变量池 · 公共请求头继承 · 模块业务流程 · AI 双模式用例设计</p>
        </div>
      </RouterLink>
      <div class="topbar-mid">
        <div class="env-chip">
          <span class="env-dot"></span>
          <select class="select sm wb-environment" aria-label="执行环境" :value="environmentId ?? ''" :disabled="busy || loading" @change="chooseEnvironment">
            <option value="">直接按 URL 发送</option>
            <option v-for="item in library.environments" :key="item.id" :value="item.id" :disabled="!item.authorized">
              {{ item.name }}{{ item.authorized ? '' : '（目标未开放）' }}
            </option>
            <optgroup label="工作台工具">
              <option value="manage">管理环境</option>
              <option value="reports">批量执行与报告</option>
              <option value="records">导入与执行记录</option>
            </optgroup>
          </select>
          <span class="env-url mono" :title="environmentTarget?.origin">{{ environmentTarget?.origin }}</span>
        </div>
      </div>
      <div class="topbar-actions">
        <button type="button" class="btn soft sm" :disabled="!ready" @click="openPool(globalScope)">
          <span>{x} 全局变量池</span><span class="pill indigo wb-global-count">{{ globalCount }}</span>
        </button>
        <button type="button" class="btn flow sm" :disabled="!ready" @click="openAi('requirement')">✨ AI 分析中心</button>
        <button type="button" class="btn primary sm" :disabled="!ready || busy" @click="view = 'workbench'; tree?.openNewProject()">+ 新建项目</button>
      </div>
    </header>

    <div v-if="loading" class="surface api-empty" role="status">正在加载接口测试工作台…</div>
    <div v-if="loadError" class="api-stack">
      <StatusMessage :message="loadError" tone="error" />
      <button class="api-btn secondary api-fit" type="button" @click="refresh">重试加载</button>
    </div>

    <ApiSplitPane v-if="ready" v-show="view === 'workbench'" class="workbench wb-main-split" storage-key="tree" unit="px"
      :initial="300" :minimum="220" :maximum="560" label="调整项目树宽度">
      <template #left>
        <ApiCaseLibrary ref="tree" :library="library" :cases="workspace.cases" :scenarios="workspace.scenarios"
          :active-case="activeFlowId === undefined ? activeTab?.caseId : undefined" :active-flow="activeFlowId" :disabled="busy"
          @select="selectCase" @open-flow="openFlow" @new-case="newCase" @open-pool="openPool($event)"
          @delete-case="item => deleteCaseById(item.id, item.name)"
          @refresh="refresh" @export="exportCase" @run-project="runProject"
          @configure-database="databaseDialog = $event" @open-sql="openProjectSql" />
      </template>
      <template #right>
        <main class="workspace" aria-label="接口及业务流程">
          <div class="open-tabs" role="group" aria-label="已打开的标签">
            <div v-for="tab in tabs" :key="'request-' + tab.key" class="open-tab" :class="{ active: activeFlowId === undefined && tab.key === activeKey }">
              <button type="button" class="wb-tab-label" :title="tab.title || '未命名接口'" @click="activate(tab)">
                <span class="method wb-tab-method" :class="'m-' + tab.method">{{ tab.method }}</span>
                <span class="tree-text">{{ tab.title.trim() || '未命名接口' }}</span>
                <span v-if="tab.dirty" class="dirty-dot" title="有未保存更改"></span>
              </button>
              <button type="button" class="open-tab-close" :aria-label="'关闭 ' + (tab.title.trim() || '未命名接口')" @click="closeTab(tab)">
                ✕
              </button>
            </div>
            <div v-for="flow in flowTabs" :key="'flow-' + flow.id" class="open-tab" :class="{ active: activeFlowId === flow.id }">
              <button type="button" class="wb-tab-label" :title="flow.name" @click="openFlow(flow)">
                <span class="pill flow wb-tab-flow">流程</span><span class="tree-text">{{ flow.name }}</span>
              </button>
              <button type="button" class="open-tab-close" :aria-label="'关闭 ' + flow.name" @click="closeFlow(flow)">✕</button>
            </div>
          </div>

          <div class="ws-body">
            <div v-if="!activeTab && activeFlowId === undefined" class="empty-state wb-empty-editor">
              <strong>未打开任何接口或流程</strong>
              <p>请点击左侧项目树中的单接口或业务流程开始调试。</p>
              <button v-if="!library.collections.length" type="button" class="btn secondary sm" :disabled="busy" @click="newCase()">+ 新建接口</button>
            </div>
            <div v-for="tab in tabs" v-show="activeFlowId === undefined && tab.key === activeKey" :key="tab.key" class="wb-request-tab">
              <ApiRequestEditor
                :ref="(el: Element | ComponentPublicInstance | null) => bindEditor(tab.key, el)"
                :title="tab.title" :collection-id="tab.collectionId" :folder-id="tab.folderId"
                :collections="library.collections" :folders="library.folders" :case-id="tab.caseId" :flow-id="tab.flowId"
                :flow-label="stepLabel(tab)" :stacked="stacked"
                :targets="library.targets" :environment-target="environmentTarget"
                :initial-request="tab.initialRequest" :initial-notice="tab.initialNotice" :show-body="!!tab.initialNotice"
                :variable-names="variableNames" :resolved-vars="resolvedVars" :chain-variables="activeChainVariables"
                :scoped-variables="scopedVariables" :inherited-headers="scopedHeaders" :csv-columns="activeCsvColumns"
                :busy="busy" :sending="sending === tab.key"
                :public-read-enabled="library.public_read_enabled" :local-send-enabled="library.local_send_enabled"
                @update:title="value => { tab.title = value; tab.dirty = true }"
                @update:collection-id="setProject(tab, $event)" @update:folder-id="setModule(tab, $event)"
                @change="value => { tab.method = value; tab.dirty = true }" @submit="send(tab, $event)"
                @save="save(tab)" @open-ai="openAi('requirement', tab)" @open-loop="openLoop(tab)"
                @change-layout="changeLayout" @return-to-flow="returnToFlow(tab)"
                @open-pool="tabName => openPool(tabName === 'headers' ? headerScopeForTab(tab) : scopeForTab(tab), tabName ?? 'fixed')"
                @variables-changed="refreshPool(true)"
                @add-to-chain="chooseFlow(tab)" @duplicate="duplicateTab(tab)"
                @export-pytest="tab.caseId && exportCase({ case_id: tab.caseId })"
                @remove="tab.caseId && deleteCaseById(tab.caseId, tab.title || '当前接口')" @import-request="openImport"
              >
                <template #response>
                  <ApiResponseView v-show="tab.resultMode !== 'loop'" :result="tab.latestRun?.steps[0]?.result" workbench
                    :running="sending === tab.key" :can-draft-bug="!!tab.latestRun" :busy="busy" :live="tab.latestRun?.live_extractions"
                    @create-bug="draftBugFromTab(tab)">
                    <template #modes>
                      <div class="segmented">
                        <button type="button" class="active" @click="tab.resultMode = 'single'">单次响应</button>
                        <button type="button" @click="tab.resultMode = 'loop'">循环迭代明细 ({{ tab.loopTotal ?? 0 }})</button>
                      </div>
                    </template>
                  </ApiResponseView>
                  <div v-show="tab.resultMode === 'loop'" class="resp-head">
                    <div class="segmented">
                      <button type="button" @click="tab.resultMode = 'single'">单次响应</button>
                      <button type="button" class="active" @click="tab.resultMode = 'loop'">循环迭代明细 ({{ tab.loopTotal ?? 0 }})</button>
                    </div>
                  </div>
                  <ApiLoopResults v-if="tab.loopId" v-show="tab.resultMode === 'loop'" :job-id="tab.loopId"
                    @rerun="value => { tab.loopId = value; tab.loopTotal = 1 }" @live="showLive" @finished="refresh" />
                  <div v-else-if="tab.resultMode === 'loop'" class="empty-state">
                    <strong>暂无循环迭代记录</strong>
                    <p>点击顶部「↻ 循环运行」按次数或 CSV 数据集执行，查看每次代入的变量明细。</p>
                  </div>
                </template>
              </ApiRequestEditor>
            </div>

          <ApiScenarioEditor v-for="flow in flowTabs" v-show="activeFlowId === flow.id" :key="flow.id"
            :scenario="flow" :cases="workspace.cases" :library="library" :environment-id="environmentId" :disabled="busy"
            :import-ticket="flowTickets[flow.id]" @saved="rememberFlow" @refresh="refresh"
            @edit-case="selectCase" @new-step="newCase" @live="showLive" />
          </div>
        </main>
      </template>
    </ApiSplitPane>

    <section v-if="ready && view !== 'workbench'" class="wb-tools-view">
      <button class="btn secondary sm api-fit" type="button" @click="view = 'workbench'">← 返回项目工作台</button>
      <ApiJobsPanel v-if="view === 'jobs'" :workspace="workspace" :library="library" :environment-id="environmentId"
        :project="projectBatch" @refresh="refresh" />

      <div v-if="view === 'hub'" class="api-stack">
        <div class="segmented api-fit">
          <button type="button" :class="{ active: hubTab === 'import' }" @click="hubTab = 'import'">导入请求 / OpenAPI / cURL</button>
          <button type="button" :class="{ active: hubTab === 'runs' }" @click="hubTab = 'runs'">运行记录</button>
          <button type="button" :class="{ active: hubTab === 'bugs' }" @click="hubTab = 'bugs'">Bug 草稿</button>
        </div>
        <ApiImportPanel v-if="hubTab === 'import'" mode="import"
          :library="library" :cases="workspace.cases" :source-location="{ collection_id: activeTab?.collectionId ?? null, folder_id: activeTab?.folderId ?? null }"
          :environment-id="environmentId" :session-variables="sessionVars"
          @open="openImport" @open-saved="selectCase" @analyze="analyzeImport" @open-ai-center="openAi('document')"
          @use-current="openAi('requirement')" @show-request="view = 'workbench'" @saved="rememberCases"
          @add-to-chain="items => chooseFlow(undefined, items)" @record-run="remember" @refresh="refresh" />
        <ApiWorkspacePanel v-else :mode="hubTab" :workspace="workspace" :run-id="historyFocus" @refresh="refresh" />
      </div>
    </section>

    <ApiAiWorkbench v-if="ready && aiOpen" :initial-mode="aiMode" :current="aiSource" :observed="aiObserved"
      :library="library" :cases="workspace.cases" :location="aiLocation" :environment-id="environmentId"
      @close="aiOpen = false" @open="openImport" @open-saved="selectCase" @saved="rememberCases"
      @add-to-chain="items => chooseFlow(undefined, items)" @record-run="remember" @refresh="refresh" />

    <ApiVariableCenter v-if="ready && poolScope" :key="poolScope.scope_type + ':' + poolScope.scope_id + ':' + poolTab"
      :initial="poolScope" :initial-tab="poolTab" :library="library" :cases="workspace.cases" :scenarios="workspace.scenarios"
      :active-case="activeTab?.caseId" :live="live" :overrides="sessionVars" @close="poolScope = undefined"
      @changed="refresh" @locate="locate" @set-override="applyOverride" @remove-override="removeOverride"
      @clear-overrides="sessionVars = {}" />

    <ApiSqlFloatingWindow v-if="ready && sqlProject" :project-name="sqlProject.name" :mode="sqlWindowMode"
      @change="sqlWindowMode = $event">
      <ApiProjectSqlPanel :key="sqlProject.id" :project="sqlProject" :revision="databaseRevision"
        @configure="databaseDialog = sqlProject" @open-knowledge="openSqlKnowledge" />
    </ApiSqlFloatingWindow>

    <ApiSqlKnowledgeDialog v-if="sqlKnowledge" :key="sqlKnowledge.connection.id"
      :project="sqlKnowledge.project" :connection="sqlKnowledge.connection" :initial-table="sqlKnowledge.table"
      @close="sqlKnowledge = undefined" />

    <ApiProjectDatabaseDialog v-if="ready && databaseDialog" :key="databaseDialog.id" :project="databaseDialog"
      :inside-sql="sqlWindowMode === 'open' && sqlProject?.id === databaseDialog.id" @close="databaseDialog = undefined" @changed="databaseRevision++"
      @open-sql="openProjectSql(databaseDialog)" />

    <div v-if="ready && envOpen" class="wb-modal-bg" @click.self="envOpen = false">
      <div class="wb-modal" role="dialog" aria-modal="true" aria-label="管理测试环境">
        <div class="wb-modal-head">
          <h2>管理测试环境</h2>
          <button type="button" class="api-icon-sm" aria-label="关闭弹窗" @click="envOpen = false"><X :size="16" /></button>
        </div>
        <div class="wb-modal-body"><ApiLibraryPanel mode="environments" :library="library" @refresh="refresh" /></div>
      </div>
    </div>

    <div v-if="loopTab" class="wb-modal-bg" @click.self="!busy && (loopTab = undefined)">
      <form class="wb-modal wb-modal-compact" role="dialog" aria-modal="true" aria-label="循环运行设置" @submit.prevent="runLoop">
        <div class="wb-modal-head">
          <h2>参数化循环运行设置</h2>
          <button type="button" class="api-icon-sm" aria-label="关闭弹窗" :disabled="busy" @click="loopTab = undefined"><X :size="16" /></button>
        </div>
        <div class="wb-modal-body">
          <div class="segmented api-fit">
            <button type="button" :class="{ active: loopMode === 'count' }" @click="loopMode = 'count'">指定次数</button>
            <button type="button" :class="{ active: loopMode === 'csv' }" @click="loopMode = 'csv'">按 CSV 运行</button>
          </div>
          <template v-if="loopMode === 'csv'">
            <label class="field"><span>CSV 数据集</span><select v-model="loopDatasetId" :disabled="busy" @change="changeLoopDataset">
              <option :value="null">请选择数据集</option>
              <option v-for="item in loopDatasets" :key="item.id" :value="item.id">{{ item.name }}（{{ item.row_count }} 行）</option>
            </select></label>
            <p v-if="!loopDatasets.length" class="api-muted">可在变量池的「CSV 数据集」中新增当前作用域的数据。</p>
            <label class="field"><span>读取方式</span><select v-model="loopReadMode" :disabled="busy">
              <option :value="null">按数据集配置</option>
              <option v-for="(label, value) in datasetModes" :key="value" :value="value">{{ label }}</option>
            </select></label>
          </template>
          <label class="field"><span>运行轮数</span><input v-model.number="loopRounds" type="number" min="1" max="100" required :disabled="busy" /></label>
          <p class="api-muted">每轮重新计算动态变量和前置脚本。未保存的请求会先保存。</p>
        </div>
        <div class="wb-modal-foot">
          <button type="button" class="api-btn secondary" :disabled="busy" @click="loopTab = undefined">取消</button>
          <button type="submit" class="btn primary sm" :disabled="busy || (loopMode === 'csv' && !loopDatasetId)">▶ 开始循环执行</button>
        </div>
      </form>
    </div>

    <div v-if="attach" class="wb-modal-bg" @click.self="!busy && (attach = undefined)">
      <form class="wb-modal wb-modal-compact" role="dialog" aria-modal="true" aria-label="加入业务流程" @submit.prevent="attachCases">
        <div class="wb-modal-head">
          <h2>加入业务流程</h2>
          <button type="button" class="api-icon-sm" aria-label="关闭弹窗" :disabled="busy" @click="attach = undefined"><X :size="16" /></button>
        </div>
        <div class="wb-modal-body">
          <label v-if="workspace.scenarios.length" class="field"><span>选择业务流程</span><select v-model="attachFlowId" :disabled="busy">
            <option :value="null">请选择业务流程</option>
            <option v-for="flow in workspace.scenarios" :key="flow.id" :value="flow.id">
              {{ [library.collections.find(item => item.id === flow.collection_id)?.name,
                library.folders.find(item => item.id === flow.folder_id)?.name, flow.name].filter(Boolean).join(' / ') }}
            </option>
          </select></label>
          <p v-else class="api-muted">先在左侧模块旁点「+」新建业务流程。</p>
        </div>
        <div class="wb-modal-foot">
          <button type="button" class="api-btn secondary" :disabled="busy" @click="attach = undefined">取消</button>
          <button type="submit" class="api-btn primary" :disabled="busy || !attachFlowId">加入步骤</button>
        </div>
      </form>
    </div>

    <ApiBugDialog v-if="bugSource" :source="bugSource" @close="bugSource = undefined"
      @saved="draft => { bugSource = undefined; pushToast('已生成 Bug 草稿 #' + draft.id + '。', 'success') }" />

    <div v-if="confirmation" class="modal-bg open wb-confirm" @click.self="answer(false)">
      <section class="modal sm" role="alertdialog" aria-modal="true" :aria-label="confirmation.title">
        <div class="modal-head">
          <h2>{{ confirmation.title }}</h2>
          <button class="icon-btn" type="button" aria-label="关闭" @click="answer(false)">✕</button>
        </div>
        <div class="modal-body"><p class="wb-confirm-text">{{ confirmation.message }}</p></div>
        <div class="modal-foot">
          <button class="btn secondary sm" type="button" @click="answer(false)">取消</button>
          <button class="btn danger sm" type="button" @click="answer(true)">确认</button>
        </div>
      </section>
    </div>

    <div class="wb-toast-stack" aria-live="polite">
      <div v-for="item in toasts" :key="item.id" class="wb-toast" :class="item.tone">{{ item.text }}</div>
    </div>
  </section>
</template>
