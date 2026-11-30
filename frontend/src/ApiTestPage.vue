<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowReactive, shallowRef, watch, type ComponentPublicInstance } from 'vue'
import { Plus, X } from '@lucide/vue'
import { useRouter } from 'vue-router'
import { account, ApiError, describeError } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'
import ApiCaseLibrary from './ApiCaseLibrary.vue'
import ApiImportPanel from './ApiImportPanel.vue'
import ApiJobsPanel from './ApiJobsPanel.vue'
import ApiLibraryPanel from './ApiLibraryPanel.vue'
import ApiRequestEditor from './ApiRequestEditor.vue'
import ApiResponseView from './ApiResponseView.vue'
import ApiScenarioEditor from './ApiScenarioEditor.vue'
import ApiWorkspacePanel from './ApiWorkspacePanel.vue'
import {
  apiRead, apiWrite, downloadFile, type ApiCase, type BugDraft, type DataRow, type ImportDraft,
  type JsonScalar, type Library, type Method, type RunRecord, type Workspace, type WorkspaceRequest,
} from './apiWorkspace'
import './apiWorkbench.css'

type SendMode = 'target' | 'local' | 'public'
type ObservedResponse = { status_code: number | null; body: string }
type Editor = { readRequest: () => WorkspaceRequest; readVariables: () => DataRow }
type Chain = { appendCases: (ids: number[]) => boolean; canAppend: (count: number) => boolean }
type ToastItem = { id: number; tone: 'success' | 'info' | 'warn' | 'danger'; text: string }
type Tab = {
  key: number; title: string; caseId?: number; collectionId: number | null; folderId: number | null
  initialRequest: WorkspaceRequest; method: Method; analysis?: ImportDraft['analysis']
  initialNotice?: string; latestRun?: RunRecord; chainVariables?: string[]; dirty: boolean
}
type DraftLocation = { collection_id: number | null; folder_id: number | null }

const router = useRouter()
const view = ref<'debug' | 'scenarios' | 'datasets' | 'jobs' | 'hub'>('debug')
const hubTab = ref<'import' | 'runs' | 'bugs'>('import')
const library = shallowRef<Library>({
  collections: [], folders: [], environments: [], datasets: [], variables: [], targets: [],
  public_read_enabled: false, local_send_enabled: false,
})
const workspace = shallowRef<Workspace>({ cases: [], scenarios: [], runs: [] })
const tabs = shallowRef<Tab[]>([])
const activeKey = ref<number>()
const editors = new Map<number, Editor>()
const chain = ref<Chain>()
const chainSummary = ref({ title: '', count: 0 })
const sessionVars = ref<DataRow>({})
const aiSource = shallowRef<ImportDraft>()
const aiObserved = shallowRef<ObservedResponse | null>(null)
const aiLocation = ref<DraftLocation>({ collection_id: null, folder_id: null })
const aiModalOpen = ref(false)
const envModalOpen = ref(false)
const varsDrawerOpen = ref(false)
const historyFocus = ref<number>()
const environmentId = ref<number | null>(null)
const busy = ref(false)
const sending = ref<number>()
const loading = ref(true)
const loadError = ref('')
const toasts = ref<ToastItem[]>([])
let tabKey = 0
let toastKey = 0
let loadVersion = 0

const activeTab = computed(() => tabs.value.find(tab => tab.key === activeKey.value))
const currentEnvironment = computed(() => library.value.environments.find(item => item.id === environmentId.value))
const environmentTarget = computed(() => library.value.targets.find(target => target.id === currentEnvironment.value?.target_id))
const sessionVarNames = computed(() => Object.keys(sessionVars.value))
const variableNames = computed(() => Array.from(new Set([
  ...sessionVarNames.value,
  ...library.value.variables.map(v => v.name),
  ...(currentEnvironment.value?.variables.map(v => v.name) ?? []),
])))
const resolvedVars = computed(() => {
  const map: Record<string, string> = {}
  for (const v of library.value.variables) map[v.name] = v.secret ? '••••' : String(v.value ?? '')
  for (const v of currentEnvironment.value?.variables ?? []) map[v.name] = v.secret ? '••••' : String(v.value ?? '')
  for (const [k, v] of Object.entries(sessionVars.value)) map[k] = String(v ?? '')
  return map
})
const ready = computed(() => !loading.value && !loadError.value)

function pushToast(text: string, tone: ToastItem['tone'] = 'info') {
  const id = ++toastKey
  toasts.value = [...toasts.value, { id, tone, text }]
  window.setTimeout(() => { toasts.value = toasts.value.filter(t => t.id !== id) }, 3000)
}

function explain(error: unknown) {
  if (error instanceof ApiError && error.status === 401) {
    account.value = null
    void router.replace('/login')
  }
  return error instanceof ApiError ? describeError(error) : error instanceof Error ? error.message : '操作失败。'
}

async function refresh() {
  const version = ++loadVersion
  try {
    const [tree, items] = await Promise.all([apiRead<Library>('/library'), apiRead<Workspace>('/workspace')])
    if (version !== loadVersion) return
    library.value = tree
    workspace.value = items
    if (environmentId.value !== null && !tree.environments.some(item => item.id === environmentId.value && item.authorized)) {
      environmentId.value = null
    }
    for (const tab of tabs.value) {
      if (tab.collectionId !== null && !tree.collections.some(item => item.id === tab.collectionId)) tab.collectionId = null
      if (tab.folderId !== null && !tree.folders.some(item => item.id === tab.folderId)) tab.folderId = null
    }
    loadError.value = ''
    if (!tabs.value.length) {
      if (items.cases.length) selectCase(items.cases[0])
      else newCase()
    }
  } catch (error) {
    if (version === loadVersion) loadError.value = explain(error)
  } finally {
    if (version === loadVersion) loading.value = false
  }
}

function activate(tab: Tab) {
  activeKey.value = tab.key
  view.value = 'debug'
}

function makeTab(settings: Omit<Tab, 'key' | 'method'>) {
  const tab = shallowReactive<Tab>({ ...settings, key: ++tabKey, method: settings.initialRequest.method })
  tabs.value = [...tabs.value, tab]
  activate(tab)
}

function newCase(location?: DraftLocation) {
  const demo = library.value.targets.some(item => item.id === 'local-demo')
  makeTab({
    title: '', collectionId: location?.collection_id ?? null, folderId: location?.folder_id ?? null,
    initialRequest: {
      target_id: demo ? 'local-demo' : 'unconfigured', origin: null, method: 'GET', path: demo ? '/items/1' : '',
      query: [], headers: [], json_body: null, assertions: [{ kind: 'status', expected: 200 }],
    },
    dirty: false,
  })
}

function selectCase(item: ApiCase, chainVariables?: string[]) {
  aiModalOpen.value = false
  const opened = tabs.value.find(tab => tab.caseId === item.id)
  if (opened) { opened.chainVariables = chainVariables; activate(opened); return }
  makeTab({
    title: item.name, caseId: item.id, collectionId: item.collection_id, folderId: item.folder_id,
    initialRequest: item.request, analysis: item.analysis, chainVariables, dirty: false,
  })
}

function openImport(draft: ImportDraft) {
  aiModalOpen.value = false
  const source = activeTab.value
  const initialNotice = ['已填入调试区，可继续修改。', ...draft.warnings].join(' ')
  makeTab({
    title: draft.name, collectionId: source?.collectionId ?? null, folderId: source?.folderId ?? null,
    initialRequest: draft.request, analysis: draft.analysis, initialNotice, dirty: true,
  })
}

function closeTab(tab: Tab, confirmChanges = true) {
  if (confirmChanges && tab.dirty && !window.confirm('关闭「' + (tab.title.trim() || '未命名接口') + '」并放弃未保存的修改？')) return
  const index = tabs.value.indexOf(tab)
  tabs.value = tabs.value.filter(item => item.key !== tab.key)
  if (activeKey.value === tab.key) {
    const next = tabs.value[Math.max(0, index - 1)]
    if (next) activate(next)
    else newCase()
  }
}

function bindEditor(key: number, element: Element | ComponentPublicInstance | null) {
  if (element === null) editors.delete(key)
  else editors.set(key, element as unknown as Editor)
}

function markChanged(tab: Tab, method: Method) {
  tab.method = method
  tab.dirty = true
}

function readEditor(tab: Tab) {
  const value = editors.get(tab.key)
  if (!value) throw new Error('请求编辑器尚未加载。')
  return value
}

function absorbExtracted(run: RunRecord) {
  let updated: DataRow | null = null
  const added: string[] = []
  for (const step of run.steps) {
    const extracted = step.result.extracted
    if (!extracted) continue
    for (const [name, value] of Object.entries(extracted)) {
      if (value === '••••') continue
      if (value === null || typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
        if (!updated) updated = { ...sessionVars.value }
        updated[name] = value as JsonScalar
        added.push(name)
      }
    }
  }
  if (updated) sessionVars.value = updated
  return added
}

function removeSessionVar(name: string) {
  const next = { ...sessionVars.value }
  delete next[name]
  sessionVars.value = next
  pushToast(`已清除临时变量 ${name}`, 'info')
}

async function perform(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  try {
    await action()
  } catch (error) {
    pushToast(explain(error), 'danger')
  } finally {
    busy.value = false
  }
}

function remember(run: RunRecord) {
  const added = absorbExtracted(run)
  workspace.value = { ...workspace.value, runs: [run, ...workspace.value.runs.filter(item => item.id !== run.id)].slice(0, 30) }
  historyFocus.value = run.id
  return added
}

function rememberCases(saved: ApiCase[]) {
  const ids = new Set(saved.map(item => item.id))
  workspace.value = { ...workspace.value, cases: [...saved, ...workspace.value.cases.filter(item => !ids.has(item.id))] }
}

async function send(tab: Tab, useSaved = false, mode: SendMode = 'target') {
  await perform(async () => {
    sending.value = tab.key
    try {
      const editor = readEditor(tab)
      const mergedVars: DataRow = { ...sessionVars.value, ...editor.readVariables() }
      const common = { environment_id: environmentId.value, variables: mergedVars }
      const id = useSaved ? tab.caseId : undefined
      const run = await (id === undefined
        ? apiWrite<RunRecord>('/debug', 'POST', {
            ...common,
            request: editor.readRequest(),
            local_send: mode === 'local',
            public_read: mode === 'public',
          }, 65_000)
        : apiWrite<RunRecord>('/cases/' + id + '/run', 'POST', common, 65_000))
      tab.latestRun = run
      const extracted = remember(run)
      const first = run.steps[0]?.result
      if (extracted.length) pushToast(`HTTP ${first?.status_code ?? '—'} · 已提取变量：${extracted.join(', ')}`, 'success')
      else if (first?.status === 'failed') pushToast(`HTTP ${first.status_code ?? '—'} · 断言未通过，可点击一键转 Bug 草稿`, 'warn')
      else if (first?.status === 'error') pushToast(first.error || '请求执行异常', 'danger')
      else pushToast(`请求成功：HTTP ${first?.status_code ?? '—'} (${first?.duration_ms ?? 0} ms)`, 'success')
      if (id !== undefined) await refresh()
    } finally {
      sending.value = undefined
    }
  })
}

async function persistCase(tab: Tab) {
  const config = readEditor(tab).readRequest()
  const id = tab.caseId
  const title = tab.title.trim() || (config.method + ' ' + config.path).slice(0, 80)
  const item = await apiWrite<ApiCase>(id === undefined ? '/cases' : '/cases/' + id, id === undefined ? 'POST' : 'PUT', {
    name: title, request: config, collection_id: tab.collectionId, folder_id: tab.folderId, analysis: tab.analysis ?? null,
  })
  tab.caseId = item.id
  tab.title = item.name
  tab.dirty = false
  rememberCases([item])
  return item
}

async function save(tab: Tab) {
  await perform(async () => {
    const saved = await persistCase(tab)
    pushToast(`接口「${saved.name}」已保存`, 'success')
  })
}

async function duplicateTab(tab: Tab) {
  await perform(async () => {
    const config = readEditor(tab).readRequest()
    makeTab({
      title: ((tab.title.trim() || config.path) + ' (副本)').slice(0, 80),
      collectionId: tab.collectionId, folderId: tab.folderId, initialRequest: config, analysis: tab.analysis, dirty: true,
    })
    pushToast('已复制为新标签页，点击「保存」可入库', 'info')
  })
}

async function duplicateCaseItem(item: ApiCase) {
  await perform(async () => {
    const copy = await apiWrite<ApiCase>('/cases', 'POST', {
      name: (item.name + ' (副本)').slice(0, 80),
      request: item.request,
      collection_id: item.collection_id,
      folder_id: item.folder_id,
      analysis: item.analysis ?? null,
    })
    rememberCases([copy])
    selectCase(copy)
    pushToast(`已复制接口「${copy.name}」`, 'success')
  })
}

async function deleteCaseById(caseId: number, title: string) {
  if (!window.confirm(`确定删除接口「${title}」？历史运行记录仍可查看。`)) return
  await perform(async () => {
    await apiWrite<void>('/cases/' + caseId, 'DELETE')
    const opened = tabs.value.find(t => t.caseId === caseId)
    if (opened) closeTab(opened, false)
    await refresh()
    pushToast(`已删除接口「${title}」`, 'info')
  })
}

async function addCurrent(tab: Tab) {
  await perform(async () => {
    const builder = chain.value
    if (!builder?.canAppend(1)) throw new Error('链路最多支持 30 个请求，或正有链路操作进行中。')
    const current = !tab.dirty && workspace.value.cases.find(item => item.id === tab.caseId)
    const saved = current || await persistCase(tab)
    if (!builder.appendCases([saved.id])) throw new Error('请求已保存，请到「接口链路」手动选择。')
    pushToast(`「${saved.name}」已加入当前链路`, 'success')
  })
}

function addSaved(items: ApiCase[]) {
  aiModalOpen.value = false
  rememberCases(items)
  if (!chain.value?.appendCases(items.map(item => item.id))) {
    pushToast('用例已入库，但当前链路空间不足', 'warn')
    return
  }
  view.value = 'scenarios'
  pushToast(`已将 ${items.length} 条用例加入接口链路`, 'success')
}

async function exportCase(scope: { case_id: number } | { collection_id: number }) {
  await perform(async () => {
    const file = await apiWrite<{ filename: string; source: string }>('/exports/pytest', 'POST', scope)
    downloadFile(file.filename, file.source, 'text/x-python')
    pushToast(`已导出 ${file.filename}`, 'success')
  })
}

async function draftBugFromTab(tab: Tab) {
  const run = tab.latestRun
  const step = run?.steps[0]
  if (!run || !step || step.result.status !== 'failed' || step.result.status_code === null) return
  await perform(async () => {
    const draft = await apiWrite<BugDraft>('/bug-drafts', 'POST', {
      kind: 'run', source_id: run.id, step_number: 1,
    })
    pushToast(`已生成 Bug 草稿 #${draft.id}，可在「导入与记录 -> Bug 草稿」查看`, 'success')
  })
}

function openHistory(run: RunRecord) {
  remember(run)
  view.value = 'hub'
  hubTab.value = 'runs'
}

function openImportHub() {
  view.value = 'hub'
  hubTab.value = 'import'
}

function analyzeImport(
  draft: ImportDraft,
  location: DraftLocation = { collection_id: null, folder_id: null },
  observed: ObservedResponse | null = null,
) {
  aiLocation.value = location
  aiSource.value = draft
  aiObserved.value = observed
  aiModalOpen.value = true
}

async function openAi(tab = activeTab.value) {
  if (!tab) { aiModalOpen.value = true; return }
  await perform(async () => {
    const config = readEditor(tab).readRequest()
    const lastResult = tab.latestRun?.steps[0]?.result
    const status = lastResult?.status_code
    const observed: ObservedResponse | null = lastResult && (lastResult.status_code !== null || lastResult.body)
      ? { status_code: lastResult.status_code, body: lastResult.body.slice(0, 4000) }
      : null
    analyzeImport({
      name: tab.title.trim() || config.method + ' ' + config.path,
      request: config,
      analysis: tab.analysis ?? { source: 'observed', status_codes: status ? [status] : [] },
      warnings: [],
    }, { collection_id: tab.collectionId, folder_id: tab.folderId }, observed)
  })
}

function onKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    aiModalOpen.value = false
    envModalOpen.value = false
    varsDrawerOpen.value = false
  }
}

watch(environmentId, () => {
  if (!loading.value) pushToast(`执行环境：${currentEnvironment.value?.name || '直接按 URL 发送'}`, 'info')
})

onMounted(() => {
  void refresh()
  window.addEventListener('keydown', onKeyDown)
})
onUnmounted(() => { window.removeEventListener('keydown', onKeyDown) })
</script>

<template>
  <section class="api-workbench" aria-label="接口测试工作台">
    <header class="surface context-bar">
      <div class="ctx-group">
        <span class="api-pill indigo"><span class="api-dot"></span>接口自动化工作台</span>
        <span class="ctx-divider"></span>
        <label for="api-env-select" style="font-size:12.5px;color:var(--muted);font-weight:600;">测试环境</label>
        <select id="api-env-select" v-model="environmentId" :disabled="busy || loading" style="min-width:175px;">
          <option :value="null">直接按 URL 发送</option>
          <option v-for="item in library.environments" :key="item.id" :value="item.id" :disabled="!item.authorized">
            {{ item.name }}{{ item.authorized ? '' : '（目标未开放）' }}
          </option>
        </select>
        <button type="button" class="api-btn secondary sm" :disabled="loading" @click="envModalOpen = true">配置环境与变量</button>
      </div>
      <div class="ctx-group">
        <span class="api-pill teal"><span class="api-dot"></span>临时变量 {{ sessionVarNames.length }} 项</span>
        <button type="button" class="api-btn soft sm" @click="varsDrawerOpen = true">变量作用域</button>
      </div>
    </header>

    <nav class="module-tabs" aria-label="接口测试功能切换">
      <button type="button" class="module-tab" :class="{ active: view === 'debug' }" @click="view = 'debug'">
        接口调试与集合 <span class="tab-badge">{{ workspace.cases.length }}</span>
      </button>
      <button type="button" class="module-tab" :class="{ active: view === 'scenarios' }" @click="view = 'scenarios'">
        接口链路 <span class="tab-badge">{{ workspace.scenarios.length }}</span>
      </button>
      <button type="button" class="module-tab" :class="{ active: view === 'datasets' }" @click="view = 'datasets'">
        测试数据集 <span class="tab-badge">{{ library.datasets.length }}</span>
      </button>
      <button type="button" class="module-tab" :class="{ active: view === 'jobs' }" @click="view = 'jobs'">
        批量执行与报告
      </button>
      <button type="button" class="module-tab" :class="{ active: view === 'hub' }" @click="view = 'hub'">
        导入与执行记录 <span class="tab-badge">{{ workspace.runs.length }}</span>
      </button>
    </nav>

    <div v-if="loading" class="surface api-empty" role="status">正在加载接口测试工作台…</div>
    <div v-if="loadError" class="api-stack">
      <StatusMessage :message="loadError" />
      <button class="api-btn secondary api-fit" type="button" @click="refresh">重试加载</button>
    </div>

    <div v-show="view === 'debug' && ready" class="api-split">
      <ApiCaseLibrary
        :library="library" :cases="workspace.cases" :runs="workspace.runs" :active-case="activeTab?.caseId" :disabled="busy"
        @select="selectCase" @new-case="newCase" @duplicate-case="duplicateCaseItem"
        @delete-case="item => deleteCaseById(item.id, item.name)" @open-run="openHistory"
        @open-import="openImportHub" @refresh="refresh" @export="exportCase"
      />

      <section class="surface editor-pane">
        <div class="req-tabs-bar" role="group" aria-label="已打开的接口标签">
          <div v-for="tab in tabs" :key="tab.key" class="req-tab" :class="{ active: tab.key === activeKey }" @click="activate(tab)">
            <span class="method-badge" :data-method="tab.method" style="min-width:34px;font-size:10px;">{{ tab.method }}</span>
            <span class="tree-text">{{ tab.title.trim() || '未命名接口' }}</span>
            <span v-if="tab.dirty" class="dirty-dot" title="有未保存更改"></span>
            <button type="button" class="req-tab-close" :aria-label="'关闭 ' + (tab.title.trim() || '未命名接口')" @click.stop="closeTab(tab)">
              <X :size="12" />
            </button>
          </div>
          <button type="button" class="api-icon-sm" style="margin:0 4px 4px;" title="新建接口标签" :disabled="busy" @click="newCase()">
            <Plus :size="15" />
          </button>
        </div>

        <div v-if="chainSummary.count" class="api-chain-strip" style="border-bottom:1px solid var(--line);">
          <div class="api-chain-strip-title">
            <strong style="font-size:12.5px;">待编排链路：{{ chainSummary.title || '当前链路' }}（{{ chainSummary.count }} 个步骤）</strong>
          </div>
          <button type="button" class="api-btn soft xs" @click="view = 'scenarios'">前往编排并运行 →</button>
        </div>

        <template v-for="tab in tabs" :key="tab.key">
          <div v-show="tab.key === activeKey" style="display:flex;flex-direction:column;flex:1 1 auto;min-width:0;">
            <ApiRequestEditor
              :ref="(el: Element | ComponentPublicInstance | null) => bindEditor(tab.key, el)"
              v-model:title="tab.title"
              v-model:collection-id="tab.collectionId"
              v-model:folder-id="tab.folderId"
              :collections="library.collections"
              :folders="library.folders"
              :case-id="tab.caseId"
              :targets="library.targets"
              :environment-target="environmentTarget"
              :initial-request="tab.initialRequest"
              :initial-notice="tab.initialNotice"
              :show-body="!!tab.initialNotice"
              :variable-names="variableNames"
              :resolved-vars="resolvedVars"
              :chain-variables="tab.chainVariables"
              :busy="busy"
              :sending="sending === tab.key"
              :public-read-enabled="library.public_read_enabled"
              :local-send-enabled="library.local_send_enabled"
              @change="markChanged(tab, $event)"
              @submit="send(tab, false, $event)"
              @save="save(tab)"
              @open-ai="openAi(tab)"
              @add-to-chain="addCurrent(tab)"
              @duplicate="duplicateTab(tab)"
              @export-pytest="tab.caseId && exportCase({ case_id: tab.caseId })"
              @remove="tab.caseId && deleteCaseById(tab.caseId, tab.title || '当前用例')"
              @import-request="openImport"
            />
            <ApiResponseView
              :result="tab.latestRun?.steps[0]?.result"
              :running="sending === tab.key"
              :can-draft-bug="tab.latestRun !== undefined"
              :busy="busy"
              @create-bug="draftBugFromTab(tab)"
            />
          </div>
        </template>
      </section>
    </div>

    <ApiScenarioEditor
      ref="chain" v-show="view === 'scenarios' && ready"
      :cases="workspace.cases" :scenarios="workspace.scenarios" :collections="library.collections"
      :environment-id="environmentId" :environment-name="currentEnvironment?.name" :disabled="busy"
      @summary="(title, count) => chainSummary = { title, count }"
      @edit-case="selectCase" @record-run="remember" @open-run="openHistory" @refresh="refresh"
    />

    <template v-if="ready">
      <ApiLibraryPanel v-if="view === 'datasets'" mode="datasets" :library="library" @refresh="refresh" />
      <ApiJobsPanel v-if="view === 'jobs'" :workspace="workspace" :library="library" :environment-id="environmentId" @refresh="refresh" />

      <div v-if="view === 'hub'" class="api-stack">
        <div class="segmented" style="justify-self:start;">
          <button type="button" :class="{ active: hubTab === 'import' }" @click="hubTab = 'import'">导入请求 / OpenAPI / cURL</button>
          <button type="button" :class="{ active: hubTab === 'runs' }" @click="hubTab = 'runs'">运行记录 ({{ workspace.runs.length }})</button>
          <button type="button" :class="{ active: hubTab === 'bugs' }" @click="hubTab = 'bugs'">Bug 草稿</button>
        </div>
        <ApiImportPanel
          v-if="hubTab === 'import'" mode="import"
          :library="library" :cases="workspace.cases" :source="aiSource" :source-location="aiLocation"
          :environment-id="environmentId" :session-variables="sessionVars"
          @open="openImport" @open-saved="selectCase" @analyze="analyzeImport"
          @use-current="openAi()" @show-request="view = 'debug'"
          @saved="rememberCases" @add-to-chain="addSaved" @record-run="remember" @refresh="refresh"
        />
        <ApiWorkspacePanel v-else :mode="hubTab" :workspace="workspace" :run-id="historyFocus" @refresh="refresh" />
      </div>
    </template>

    <!-- AI 生成用例弹窗 -->
    <div v-show="ready && aiModalOpen" class="wb-modal-bg" @click.self="aiModalOpen = false">
      <div class="wb-modal" role="dialog" aria-modal="true" aria-label="AI 生成接口测试用例">
        <div class="wb-modal-head">
          <div>
            <h2>AI 分析接口与生成自动化测试用例</h2>
            <p style="font-size:12px;color:var(--muted);margin-top:3px;">结合当前请求参数与实测响应生成多维度用例草稿，勾选后可直接入库并批量回归</p>
          </div>
          <button type="button" class="api-icon-sm" aria-label="关闭弹窗" @click="aiModalOpen = false"><X :size="16" /></button>
        </div>
        <div class="wb-modal-body">
          <ApiImportPanel
            v-if="ready" mode="ai"
            :library="library" :cases="workspace.cases" :source="aiSource" :source-location="aiLocation"
            :observed-response="aiObserved" :environment-id="environmentId" :session-variables="sessionVars"
            @open="openImport" @open-saved="selectCase" @analyze="analyzeImport"
            @use-current="openAi()" @show-request="aiModalOpen = false"
            @saved="rememberCases" @add-to-chain="addSaved" @record-run="remember" @refresh="refresh"
          />
        </div>
        <div class="wb-modal-foot">
          <button type="button" class="api-btn secondary" @click="aiModalOpen = false">关闭</button>
        </div>
      </div>
    </div>

    <!-- 环境与变量配置弹窗 -->
    <div v-if="ready && envModalOpen" class="wb-modal-bg" @click.self="envModalOpen = false">
      <div class="wb-modal" role="dialog" aria-modal="true" aria-label="环境与变量管理">
        <div class="wb-modal-head">
          <h2>测试环境与变量管理</h2>
          <button type="button" class="api-icon-sm" aria-label="关闭弹窗" @click="envModalOpen = false"><X :size="16" /></button>
        </div>
        <div class="wb-modal-body">
          <ApiLibraryPanel mode="environments" :library="library" @refresh="refresh" />
        </div>
        <div class="wb-modal-foot">
          <button type="button" class="api-btn primary" @click="envModalOpen = false">完成</button>
        </div>
      </div>
    </div>

    <!-- 变量作用域抽屉 -->
    <div v-if="varsDrawerOpen" class="wb-drawer-bg" @click.self="varsDrawerOpen = false">
      <div class="wb-drawer" role="dialog" aria-modal="true" aria-label="变量作用域">
        <div class="wb-modal-head">
          <h2>变量作用域与解析优先级</h2>
          <button type="button" class="api-icon-sm" aria-label="关闭抽屉" @click="varsDrawerOpen = false"><X :size="16" /></button>
        </div>
        <div class="wb-modal-body" style="flex:1;">
          <div class="info-box indigo"><strong>优先级：</strong>请求内临时变量 > 会话提取变量 > 数据集变量 > 当前测试环境 > 工作区变量。</div>

          <div>
            <h3 style="margin-bottom:6px;">1. 会话提取变量（{{ sessionVarNames.length }} 项）</h3>
            <table v-if="sessionVarNames.length" class="kv-table">
              <thead><tr><th>变量名</th><th>当前值</th><th style="width:36px;"></th></tr></thead>
              <tbody>
                <tr v-for="(val, name) in sessionVars" :key="name">
                  <td class="mono" style="font-weight:700;color:var(--accent-text);" v-text="'{{' + name + '}}'"></td>
                  <td class="mono" style="word-break:break-all;">{{ String(val) }}</td>
                  <td><button type="button" class="api-icon-sm" @click="removeSessionVar(String(name))"><X :size="13" /></button></td>
                </tr>
              </tbody>
            </table>
            <p v-else class="api-muted">暂无提取变量。在接口「后置提取」配置规则并发送后会自动写入。</p>
          </div>

          <div>
            <h3 style="margin-bottom:6px;">2. 当前测试环境变量（{{ currentEnvironment?.name || '未绑定环境' }}）</h3>
            <table v-if="currentEnvironment?.variables.length" class="kv-table">
              <thead><tr><th>变量名</th><th>值</th><th style="width:65px;">类型</th></tr></thead>
              <tbody>
                <tr v-for="v in currentEnvironment.variables" :key="v.name">
                  <td class="mono">{{ v.name }}</td>
                  <td class="mono">{{ v.secret ? '••••' : String(v.value ?? '') }}</td>
                  <td><span class="api-pill" :class="v.secret ? 'amber' : 'neutral'" style="font-size:10.5px;">{{ v.secret ? '密文' : '明文' }}</span></td>
                </tr>
              </tbody>
            </table>
            <p v-else class="api-muted">当前环境暂无变量，可点顶部「配置环境与变量」添加。</p>
          </div>

          <div>
            <h3 style="margin-bottom:6px;">3. 工作区全局变量（{{ library.variables.length }} 项）</h3>
            <table v-if="library.variables.length" class="kv-table">
              <thead><tr><th>变量名</th><th>值</th><th style="width:65px;">类型</th></tr></thead>
              <tbody>
                <tr v-for="v in library.variables" :key="v.name">
                  <td class="mono">{{ v.name }}</td>
                  <td class="mono">{{ v.secret ? '••••' : String(v.value ?? '') }}</td>
                  <td><span class="api-pill" :class="v.secret ? 'amber' : 'neutral'" style="font-size:10.5px;">{{ v.secret ? '密文' : '明文' }}</span></td>
                </tr>
              </tbody>
            </table>
            <p v-else class="api-muted">暂无工作区全局变量。</p>
          </div>
        </div>
        <div class="wb-modal-foot">
          <button type="button" class="api-btn secondary" :disabled="!sessionVarNames.length" @click="sessionVars = {}; pushToast('已清空会话提取变量', 'info')">清空提取变量</button>
          <button type="button" class="api-btn primary" @click="varsDrawerOpen = false">关闭</button>
        </div>
      </div>
    </div>

    <!-- 右下角 Toast 提示 -->
    <div class="wb-toast-stack" aria-live="polite">
      <div v-for="t in toasts" :key="t.id" class="wb-toast" :class="t.tone">
        <span>{{ t.text }}</span>
      </div>
    </div>
  </section>
</template>