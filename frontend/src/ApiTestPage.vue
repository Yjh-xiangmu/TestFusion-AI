<script setup lang="ts">
import { computed, onMounted, ref, shallowReactive, shallowRef, watch, type ComponentPublicInstance } from 'vue'
import { Activity, GitBranch, Plus, Save, Sparkles, X } from '@lucide/vue'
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
  apiRead, apiWrite, downloadFile, type ApiCase, type DataRow, type ImportDraft, type Library, type Method,
  type RunRecord, type Workspace, type WorkspaceRequest,
} from './apiWorkspace'
import './apiWorkbench.css'

type Editor = { readRequest: () => WorkspaceRequest; readVariables: () => DataRow }
type Chain = { appendCases: (ids: number[]) => boolean; canAppend: (count: number) => boolean }
type Tab = {
  key: number; title: string; caseId?: number; collectionId: number | null; folderId: number | null
  initialRequest: WorkspaceRequest; method: Method; analysis?: ImportDraft['analysis']
  initialNotice?: string; latestRun?: RunRecord; chainVariables?: string[]; dirty: boolean
}
type DraftLocation = { collection_id: number | null; folder_id: number | null }
const views = [
  { id: 'debug', label: '请求调试' }, { id: 'scenarios', label: '接口链路' },
  { id: 'import', label: '导入' }, { id: 'ai', label: 'AI 用例' },
  { id: 'datasets', label: '测试数据集' },
  { id: 'jobs', label: '批量与报告' }, { id: 'runs', label: '运行记录' }, { id: 'bugs', label: 'Bug 草稿' },
] as const
type View = typeof views[number]['id'] | 'environments'

const router = useRouter()
const view = ref<View>('debug')
const library = shallowRef<Library>({ collections: [], folders: [], environments: [], datasets: [], variables: [], targets: [], public_read_enabled: false })
const workspace = shallowRef<Workspace>({ cases: [], scenarios: [], runs: [] })
const tabs = shallowRef<Tab[]>([])
const activeKey = ref<number>()
const editors = new Map<number, Editor>()
const chain = ref<Chain>()
const chainSummary = ref({ title: '', count: 0 })
const aiSource = shallowRef<ImportDraft>()
const aiLocation = ref<DraftLocation>({ collection_id: null, folder_id: null })
const historyFocus = ref<number>()
const environmentId = ref<number | null>(null)
const environmentMenu = ref<HTMLDetailsElement>()
const busy = ref(false)
const sending = ref<number>()
const loading = ref(true)
const loadError = ref('')
const message = ref('')
const failure = ref('')
let tabKey = 0
let loadVersion = 0

const activeTab = computed(() => tabs.value.find(tab => tab.key === activeKey.value))
const currentEnvironment = computed(() => library.value.environments.find(item => item.id === environmentId.value))
const environmentTarget = computed(() => library.value.targets.find(target => target.id === currentEnvironment.value?.target_id))
const variableNames = computed(() => Array.from(new Set([
  ...library.value.variables.map(variable => variable.name),
  ...(currentEnvironment.value?.variables.map(variable => variable.name) ?? []),
])))
const ready = computed(() => !loading.value && !loadError.value)

watch(view, () => { failure.value = ''; message.value = '' })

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
    if (environmentId.value !== null && !tree.environments.some(item => item.id === environmentId.value && item.authorized)) environmentId.value = null
    for (const tab of tabs.value) {
      if (tab.collectionId !== null && !tree.collections.some(item => item.id === tab.collectionId)) tab.collectionId = null
      if (tab.folderId !== null && !tree.folders.some(item => item.id === tab.folderId)) tab.folderId = null
    }
    loadError.value = ''
    if (!tabs.value.length) newCase()
  } catch (error) {
    if (version === loadVersion) loadError.value = explain(error)
  } finally {
    if (version === loadVersion) loading.value = false
  }
}

function activate(tab: Tab) {
  activeKey.value = tab.key
  view.value = 'debug'
  failure.value = ''
  message.value = ''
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
      target_id: demo ? 'local-demo' : 'unconfigured', method: 'GET', path: demo ? '/items/1' : '/',
      query: [], headers: [], json_body: null, assertions: [{ kind: 'status', expected: 200 }],
    },
    dirty: false,
  })
}

function selectCase(item: ApiCase, chainVariables?: string[]) {
  const opened = tabs.value.find(tab => tab.caseId === item.id)
  if (opened) { opened.chainVariables = chainVariables; activate(opened); return }
  makeTab({ title: item.name, caseId: item.id, collectionId: item.collection_id, folderId: item.folder_id,
    initialRequest: item.request, analysis: item.analysis, chainVariables, dirty: false })
}

function openImport(draft: ImportDraft) {
  const source = activeTab.value
  const initialNotice = ['已填入请求，可继续编辑。', ...draft.warnings].join(' ')
  makeTab({ title: draft.name, collectionId: source?.collectionId ?? null, folderId: source?.folderId ?? null,
    initialRequest: draft.request, analysis: draft.analysis, initialNotice, dirty: true })
}

function closeTab(tab: Tab, confirmChanges = true) {
  if (confirmChanges && tab.dirty && !window.confirm('关闭「' + (tab.title.trim() || '未命名请求') + '」并放弃未保存的修改？')) return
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

function moveCollection(tab: Tab) {
  tab.folderId = null
  tab.dirty = true
}

function readEditor(tab: Tab) {
  const value = editors.get(tab.key)
  if (!value) throw new Error('请求编辑器尚未加载。')
  return value
}

async function perform(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  failure.value = ''
  message.value = ''
  try {
    await action()
  } catch (error) {
    failure.value = explain(error)
  } finally {
    busy.value = false
  }
}

function remember(run: RunRecord) {
  workspace.value = { ...workspace.value, runs: [run, ...workspace.value.runs.filter(item => item.id !== run.id)].slice(0, 30) }
  historyFocus.value = run.id
}

function rememberCases(saved: ApiCase[]) {
  const ids = new Set(saved.map(item => item.id))
  workspace.value = { ...workspace.value, cases: [...saved, ...workspace.value.cases.filter(item => !ids.has(item.id))] }
}

async function send(tab: Tab, useSaved = false, publicRead = false) {
  await perform(async () => {
    sending.value = tab.key
    try {
      const editor = readEditor(tab)
      const common = { environment_id: environmentId.value, variables: editor.readVariables() }
      const id = useSaved ? tab.caseId : undefined
      const run = await (id === undefined
        ? apiWrite<RunRecord>('/debug', 'POST', { ...common, request: editor.readRequest(), public_read: publicRead }, 65_000)
        : apiWrite<RunRecord>('/cases/' + id + '/run', 'POST', common, 65_000))
      tab.latestRun = run
      remember(run)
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
    await persistCase(tab)
    message.value = '已保存请求。'
  })
}

async function duplicate(tab: Tab) {
  await perform(async () => {
    const config = readEditor(tab).readRequest()
    makeTab({ title: ((tab.title.trim() || config.path) + ' 副本').slice(0, 80),
      collectionId: tab.collectionId, folderId: tab.folderId, initialRequest: config, analysis: tab.analysis, dirty: true })
  })
}

async function addCurrent(tab: Tab) {
  await perform(async () => {
    const builder = chain.value
    if (!builder?.canAppend(1)) throw new Error('链路最多支持 30 个请求，或正有链路操作进行中。')
    const current = !tab.dirty && workspace.value.cases.find(item => item.id === tab.caseId)
    const saved = current || await persistCase(tab)
    if (!builder.appendCases([saved.id])) throw new Error('请求已保存。请到「接口链路」选择它。')
    message.value = '「' + saved.name + '」已加入当前链路。'
  })
}

function addSaved(items: ApiCase[]) {
  rememberCases(items)
  if (!chain.value?.appendCases(items.map(item => item.id))) {
    failure.value = '用例已保存。当前链路空间不足或正在操作。'
    return
  }
  view.value = 'scenarios'
}

function chainChanged(title: string, count: number) {
  chainSummary.value = { title, count }
}

async function removeCase(tab: Tab) {
  if (tab.caseId === undefined || !window.confirm('删除「' + tab.title + '」？历史记录仍可查看。')) return
  await perform(async () => {
    await apiWrite<void>('/cases/' + tab.caseId, 'DELETE')
    closeTab(tab, false)
    await refresh()
    message.value = '已删除用例。'
  })
}

async function exportCase(scope: { case_id: number } | { collection_id: number }) {
  await perform(async () => {
    const file = await apiWrite<{ filename: string; source: string }>('/exports/pytest', 'POST', scope)
    downloadFile(file.filename, file.source, 'text/x-python')
  })
}

function exportTab(tab: Tab) {
  if (tab.caseId !== undefined) void exportCase({ case_id: tab.caseId })
}

function openHistory(run: RunRecord) {
  remember(run)
  view.value = 'runs'
}

function showRequest() {
  if (activeTab.value) activate(activeTab.value)
  else newCase()
}

function analyzeImport(draft: ImportDraft, location: DraftLocation = { collection_id: null, folder_id: null }) {
  aiLocation.value = location
  aiSource.value = draft
  view.value = 'ai'
}

async function openAi(tab = activeTab.value) {
  if (!tab) { view.value = 'ai'; return }
  await perform(async () => {
    const config = readEditor(tab).readRequest()
    const status = tab.latestRun?.steps[0]?.result.status_code
    analyzeImport({
      name: tab.title.trim() || config.method + ' ' + config.path,
      request: config, analysis: tab.analysis ?? { source: 'observed', status_codes: status ? [status] : [] }, warnings: [],
    }, { collection_id: tab.collectionId, folder_id: tab.folderId })
  })
}

function chooseView(next: View) {
  if (environmentMenu.value) environmentMenu.value.open = false
  if (next === 'ai' && !aiSource.value) void openAi()
  else view.value = next
}

onMounted(() => { void refresh() })
</script>

<template>
  <section class="api-workbench" aria-label="接口测试">
    <header class="api-page-head">
      <div class="api-page-title"><Activity :size="22" aria-hidden="true" /><h1>接口测试</h1></div>
      <details ref="environmentMenu" class="api-environment-menu">
        <summary class="button secondary">{{ currentEnvironment?.name || '高级设置' }}</summary>
        <div class="surface api-environment-controls">
          <label class="field api-environment-select">执行环境
            <select v-model="environmentId" :disabled="busy || loading" aria-label="执行环境">
              <option :value="null">使用请求中的 URL</option>
              <option v-for="item in library.environments" :key="item.id" :value="item.id" :disabled="!item.authorized">
                {{ item.name }}{{ item.authorized ? '' : '（目标未开放）' }}
              </option>
            </select>
          </label>
          <button type="button" class="button secondary" @click="chooseView('environments')">管理环境与变量</button>
        </div>
      </details>
    </header>

    <nav class="api-navigation" aria-label="接口测试工作区">
      <button v-for="entry in views" :key="entry.id" type="button" :aria-pressed="view === entry.id" @click="chooseView(entry.id)">
        {{ entry.label }}
      </button>
    </nav>

    <div v-if="loading" class="surface api-empty" role="status">正在加载接口工作台…</div>
    <div v-if="loadError" class="api-stack">
      <StatusMessage :message="loadError" /><button class="button secondary" type="button" @click="refresh">重试加载</button>
    </div>
    <StatusMessage :message="failure || message" :tone="failure ? 'error' : 'success'" />

    <div v-show="view === 'debug' && ready" class="api-debug-layout">
      <ApiCaseLibrary :library="library" :cases="workspace.cases" :active-case="activeTab?.caseId" :disabled="busy"
        @select="selectCase" @new-case="newCase" @refresh="refresh" @export="exportCase" />
      <div class="api-stack api-debug-main">
        <div class="surface api-request-tabs" role="group" aria-label="打开的请求">
          <div v-for="tab in tabs" :key="tab.key" class="api-request-tab" :class="{ 'is-current': tab.key === activeKey }">
            <button type="button" class="api-request-tab-label" :aria-pressed="tab.key === activeKey" :disabled="busy" @click="activate(tab)">
              <span class="api-method" :data-method="tab.method">{{ tab.method }}</span>
              <span>{{ tab.title.trim() || '未命名请求' }}</span>
              <span v-if="tab.dirty" class="api-request-dirty" title="有未保存的修改" aria-label="有未保存的修改"></span>
            </button>
            <button type="button" class="api-request-tab-close" :aria-label="'关闭 ' + (tab.title.trim() || '未命名请求')" :disabled="busy" @click="closeTab(tab)">
              <X :size="14" aria-hidden="true" />
            </button>
          </div>
          <button class="icon-button api-request-tab-add" type="button" aria-label="新建请求标签" title="新建请求标签" :disabled="busy" @click="newCase()"><Plus :size="16" /></button>
        </div>

        <div v-if="chainSummary.count" class="surface api-chain-strip">
          <GitBranch :size="17" aria-hidden="true" />
          <div class="api-chain-strip-title"><strong>{{ chainSummary.title || '当前链路' }}</strong><span class="api-muted">{{ chainSummary.count }} 个请求</span></div>
          <button class="button secondary" type="button" @click="chooseView('scenarios')">编排并运行</button>
        </div>

        <template v-for="tab in tabs" :key="tab.key">
          <div v-show="tab.key === activeKey" class="api-stack">
            <section class="surface api-card api-request-toolbar" aria-label="请求操作">
              <label class="field api-request-title">请求名称<input v-model="tab.title" maxlength="80" placeholder="未命名请求" :disabled="busy" @input="tab.dirty = true"></label>
              <div class="api-actions">
                <button class="button secondary" type="button" :disabled="busy" @click="save(tab)"><Save :size="15" aria-hidden="true" /> 保存请求</button>
                <button class="button secondary api-chain-button" type="button" :disabled="busy" title="保存当前请求并将它添加到链路" @click="addCurrent(tab)"><GitBranch :size="15" aria-hidden="true" /> 加入链路</button>
                <button class="button secondary api-ai-button" type="button" :disabled="busy" @click="openAi(tab)"><Sparkles :size="14" aria-hidden="true" /> AI 生成用例</button>
              </div>
              <details class="api-request-placement">
                <summary>{{ library.collections.find(item => item.id === tab.collectionId)?.name ?? '未归类' }}{{ tab.folderId ? ' / ' + (library.folders.find(item => item.id === tab.folderId)?.name ?? '目录') : '' }} · 归档与更多操作</summary>
                <div class="api-columns">
                  <label class="field">保存到集合<select v-model="tab.collectionId" :disabled="busy" @change="moveCollection(tab)">
                    <option :value="null">未归类</option><option v-for="item in library.collections" :key="item.id" :value="item.id">{{ item.name }}</option>
                  </select></label>
                  <label class="field">保存到目录<select v-model="tab.folderId" :disabled="busy || tab.collectionId === null" @change="tab.dirty = true">
                    <option :value="null">集合根目录</option><option v-for="item in library.folders.filter(folder => folder.collection_id === tab.collectionId)" :key="item.id" :value="item.id">{{ item.name }}</option>
                  </select></label>
                </div>
                <div class="api-actions">
                  <button class="button secondary" :disabled="busy" type="button" @click="duplicate(tab)">复制为新请求</button>
                  <button v-if="tab.caseId" class="button secondary" :disabled="busy" type="button" @click="send(tab, true)">运行已保存用例</button>
                  <button v-if="tab.caseId" class="button secondary" :disabled="busy" type="button" @click="exportTab(tab)">导出 Pytest</button>
                  <button v-if="tab.caseId" class="button secondary api-danger" :disabled="busy" type="button" @click="removeCase(tab)">删除用例</button>
                </div>
              </details>
            </section>

            <div class="api-request-layout">
              <ApiRequestEditor :ref="(element: Element | ComponentPublicInstance | null) => bindEditor(tab.key, element)" :targets="library.targets" :environment-target="environmentTarget"
                :initial-request="tab.initialRequest" :initial-notice="tab.initialNotice" :show-body="!!tab.initialNotice"
                :variable-names="variableNames" :chain-variables="tab.chainVariables" :busy="busy" :public-read-enabled="library.public_read_enabled"
                @change="markChanged(tab, $event)" @submit="send(tab, false, $event)" @import-request="openImport" />
              <div class="api-stack">
                <ApiResponseView :result="tab.latestRun?.steps[0]?.result" :running="sending === tab.key" />
                <button v-if="tab.latestRun" class="button secondary api-fit" type="button" @click="tab.latestRun && openHistory(tab.latestRun)">查看运行记录 #{{ tab.latestRun.id }}</button>
              </div>
            </div>
          </div>
        </template>
      </div>
    </div>

    <ApiScenarioEditor ref="chain" v-show="view === 'scenarios' && ready" :cases="workspace.cases"
      :scenarios="workspace.scenarios" :collections="library.collections" :environment-id="environmentId" :environment-name="currentEnvironment?.name"
      :disabled="busy" @summary="chainChanged" @edit-case="selectCase" @record-run="remember" @open-run="openHistory" @refresh="refresh" />

    <ApiImportPanel v-show="ready && (view === 'import' || view === 'ai')" :mode="view === 'ai' ? 'ai' : 'import'"
      :library="library" :cases="workspace.cases" :source="aiSource" :source-location="aiLocation"
      @open="openImport" @open-saved="selectCase" @analyze="analyzeImport" @use-current="openAi()" @show-request="showRequest"
      @saved="rememberCases" @add-to-chain="addSaved" @refresh="refresh" />

    <template v-if="ready">
      <ApiLibraryPanel v-if="view === 'environments' || view === 'datasets'" :key="view" :mode="view" :library="library" @refresh="refresh" />
      <ApiJobsPanel v-if="view === 'jobs'" :workspace="workspace" :library="library" :environment-id="environmentId" @refresh="refresh" />
      <ApiWorkspacePanel v-if="view === 'runs' || view === 'bugs'" :mode="view" :workspace="workspace" :run-id="historyFocus" @refresh="refresh" />
    </template>
  </section>
</template>
