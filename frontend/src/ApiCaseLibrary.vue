<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { Boxes, ChevronDown, Copy, Download, Folder as FolderIcon, Pencil, Plus, Search, Trash2 } from '@lucide/vue'
import { describeError } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'
import { apiWrite, outcomeLabels, timeLabel, type ApiCase, type Library, type RunRecord } from './apiWorkspace'

type Location = { collection_id: number | null; folder_id: number | null }
type EditTarget =
  | { kind: 'collection'; id?: number; name: string }
  | { kind: 'folder'; id?: number; collection_id: number; name: string }
  | { kind: 'case'; item: ApiCase; name: string }

const props = defineProps<{
  library: Library
  cases: ApiCase[]
  runs: RunRecord[]
  activeCase?: number
  disabled: boolean
}>()

const emit = defineEmits<{
  select: [item: ApiCase]
  newCase: [location: Location]
  duplicateCase: [item: ApiCase]
  deleteCase: [item: ApiCase]
  openRun: [run: RunRecord]
  openImport: []
  refresh: []
  export: [scope: { collection_id: number }]
}>()

const mode = ref<'tree' | 'history'>('tree')
const search = ref('')
const selectedColId = ref<number | null>(null)
const selectedFolderId = ref<number | null>(null)
const collapsed = reactive<Record<string, boolean>>({})
const editing = ref<EditTarget>()
const busy = ref(false)
const error = ref('')

const keyword = computed(() => search.value.trim().toLowerCase())

function matchesCase(item: ApiCase) {
  if (!keyword.value) return true
  const text = `${item.name} ${item.request.method} ${item.request.origin ?? ''}${item.request.path}`.toLowerCase()
  return text.includes(keyword.value)
}

const treeCollections = computed(() => {
  return props.library.collections.map(col => {
    const colCases = props.cases.filter(c => c.collection_id === col.id && c.folder_id === null && matchesCase(c))
    const folders = props.library.folders
      .filter(f => f.collection_id === col.id)
      .map(folder => ({
        folder,
        cases: props.cases.filter(c => c.collection_id === col.id && c.folder_id === folder.id && matchesCase(c)),
      }))
      .filter(entry => !keyword.value || entry.cases.length > 0 || entry.folder.name.toLowerCase().includes(keyword.value))
    return { col, cases: colCases, folders }
  }).filter(entry => !keyword.value || entry.cases.length > 0 || entry.folders.length > 0 || entry.col.name.toLowerCase().includes(keyword.value))
})

const uncategorized = computed(() => props.cases.filter(c => c.collection_id === null && matchesCase(c)))

const visibleRuns = computed(() => {
  if (!keyword.value) return props.runs
  return props.runs.filter(r => r.name.toLowerCase().includes(keyword.value))
})

function isOpen(key: string) {
  return Boolean(keyword.value) || !collapsed[key]
}

function toggleKey(key: string) {
  collapsed[key] = !collapsed[key]
}

function selectCollection(colId: number) {
  selectedColId.value = colId
  selectedFolderId.value = null
  toggleKey('c' + colId)
}

function selectFolder(colId: number, folderId: number) {
  selectedColId.value = colId
  selectedFolderId.value = folderId
  toggleKey('f' + folderId)
}

function startNewFolder(colId?: number) {
  const targetCol = colId ?? selectedColId.value ?? props.library.collections[0]?.id
  if (targetCol === undefined) {
    error.value = '请先新建一个集合，再在集合下创建目录。'
    return
  }
  error.value = ''
  editing.value = { kind: 'folder', collection_id: targetCol, name: '' }
}

async function saveEdit() {
  const target = editing.value
  if (!target || !target.name.trim() || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const name = target.name.trim()
    if (target.kind === 'collection') {
      await apiWrite(target.id ? '/collections/' + target.id : '/collections', target.id ? 'PUT' : 'POST', { name })
    } else if (target.kind === 'folder') {
      await apiWrite(
        target.id ? '/folders/' + target.id : '/folders',
        target.id ? 'PUT' : 'POST',
        target.id ? { name } : { name, collection_id: target.collection_id },
      )
      collapsed['c' + target.collection_id] = false
    } else {
      await apiWrite('/cases/' + target.item.id, 'PUT', {
        name,
        request: target.item.request,
        collection_id: target.item.collection_id,
        folder_id: target.item.folder_id,
        analysis: target.item.analysis ?? null,
      })
    }
    editing.value = undefined
    emit('refresh')
  } catch (failure) {
    error.value = describeError(failure)
  } finally {
    busy.value = false
  }
}

async function removeCollection(id: number, name: string) {
  if (busy.value || !window.confirm(`确定删除集合「${name}」？集合内的接口将移入「未归类」保留。`)) return
  busy.value = true
  error.value = ''
  try {
    await apiWrite('/collections/' + id, 'DELETE')
    if (selectedColId.value === id) { selectedColId.value = null; selectedFolderId.value = null }
    emit('refresh')
  } catch (failure) {
    error.value = describeError(failure)
  } finally {
    busy.value = false
  }
}

async function removeFolder(id: number, name: string) {
  if (busy.value || !window.confirm(`确定删除目录「${name}」？目录内的接口将保留。`)) return
  busy.value = true
  error.value = ''
  try {
    await apiWrite('/folders/' + id, 'DELETE')
    if (selectedFolderId.value === id) selectedFolderId.value = null
    emit('refresh')
  } catch (failure) {
    error.value = describeError(failure)
  } finally {
    busy.value = false
  }
}

function runPillTone(status: string) {
  if (status === 'passed' || status === 'completed') return 'teal'
  if (status === 'failed' || status === 'error') return 'red'
  return 'neutral'
}
</script>

<template>
  <aside class="surface tree-pane" aria-label="接口集合与历史">
    <div class="tree-head">
      <label class="search-wrap">
        <Search :size="14" aria-hidden="true" />
        <input v-model="search" type="search" placeholder="搜索接口名称、方法或路径..." aria-label="搜索接口" />
      </label>
      <div class="tree-btn-row">
        <button type="button" class="api-btn secondary xs" :disabled="disabled || busy" @click="editing = { kind: 'collection', name: '' }">+ 集合</button>
        <button type="button" class="api-btn secondary xs" :disabled="disabled || busy" @click="startNewFolder()">+ 目录</button>
        <button type="button" class="api-btn primary xs" :disabled="disabled || busy" @click="emit('newCase', { collection_id: selectedColId, folder_id: selectedFolderId })">+ 接口</button>
        <button type="button" class="api-btn secondary xs" :disabled="disabled || busy" @click="emit('openImport')">导入</button>
      </div>
    </div>

    <div class="mini-tabs">
      <button type="button" class="mini-tab" :class="{ active: mode === 'tree' }" @click="mode = 'tree'">集合树 ({{ cases.length }})</button>
      <button type="button" class="mini-tab" :class="{ active: mode === 'history' }" @click="mode = 'history'">请求历史 ({{ runs.length }})</button>
    </div>

    <div class="tree-scroll">
      <StatusMessage :message="error" />

      <form v-if="editing" class="tree-inline-form" @submit.prevent="saveEdit">
        <strong style="font-size:12px;">
          {{ editing.kind === 'collection' ? (editing.id ? '重命名集合' : '新建集合') : editing.kind === 'folder' ? (editing.id ? '重命名目录' : '新建目录') : '重命名接口' }}
        </strong>
        <input v-model="editing.name" type="text" required maxlength="80" placeholder="输入名称..." :disabled="busy" />
        <div class="api-actions">
          <button type="submit" class="api-btn primary xs" :disabled="busy || !editing.name.trim()">保存</button>
          <button type="button" class="api-btn secondary xs" :disabled="busy" @click="editing = undefined">取消</button>
        </div>
      </form>

      <template v-if="mode === 'tree'">
        <div v-for="entry in treeCollections" :key="entry.col.id" style="margin-bottom:5px;">
          <div class="tree-row bold" :class="{ active: selectedColId === entry.col.id && selectedFolderId === null }" @click="selectCollection(entry.col.id)">
            <ChevronDown :size="13" class="chev" :class="{ shut: !isOpen('c' + entry.col.id) }" aria-hidden="true" />
            <Boxes :size="14" style="color:var(--indigo);flex-shrink:0;" aria-hidden="true" />
            <span class="tree-text" :title="entry.col.name">{{ entry.col.name }}</span>
            <span class="tree-ops" @click.stop>
              <button type="button" class="api-icon-sm" title="新增接口" :disabled="disabled || busy" @click="emit('newCase', { collection_id: entry.col.id, folder_id: null })"><Plus :size="13" /></button>
              <button type="button" class="api-icon-sm" title="新建目录" :disabled="disabled || busy" @click="startNewFolder(entry.col.id)"><FolderIcon :size="12" /></button>
              <button type="button" class="api-icon-sm" title="导出 Pytest" :disabled="disabled || busy" @click="emit('export', { collection_id: entry.col.id })"><Download :size="12" /></button>
              <button type="button" class="api-icon-sm" title="重命名集合" :disabled="disabled || busy" @click="editing = { kind: 'collection', id: entry.col.id, name: entry.col.name }"><Pencil :size="12" /></button>
              <button type="button" class="api-icon-sm api-danger" title="删除集合" :disabled="disabled || busy" @click="removeCollection(entry.col.id, entry.col.name)"><Trash2 :size="12" /></button>
            </span>
          </div>

          <div v-if="isOpen('c' + entry.col.id)" class="tree-children">
            <div v-for="item in entry.cases" :key="item.id" class="tree-row" :class="{ active: activeCase === item.id }" @click="emit('select', item)">
              <span class="method-badge" :data-method="item.request.method">{{ item.request.method }}</span>
              <span class="tree-text" :title="item.name">{{ item.name }}</span>
              <span class="tree-ops" @click.stop>
                <button type="button" class="api-icon-sm" title="复制接口" :disabled="disabled || busy" @click="emit('duplicateCase', item)"><Copy :size="12" /></button>
                <button type="button" class="api-icon-sm" title="重命名" :disabled="disabled || busy" @click="editing = { kind: 'case', item, name: item.name }"><Pencil :size="12" /></button>
                <button type="button" class="api-icon-sm api-danger" title="删除接口" :disabled="disabled || busy" @click="emit('deleteCase', item)"><Trash2 :size="12" /></button>
              </span>
            </div>

            <div v-for="sub in entry.folders" :key="sub.folder.id">
              <div class="tree-row bold" :class="{ active: selectedFolderId === sub.folder.id }" @click="selectFolder(entry.col.id, sub.folder.id)">
                <ChevronDown :size="13" class="chev" :class="{ shut: !isOpen('f' + sub.folder.id) }" aria-hidden="true" />
                <FolderIcon :size="13" style="color:var(--amber);flex-shrink:0;" aria-hidden="true" />
                <span class="tree-text" :title="sub.folder.name">{{ sub.folder.name }}</span>
                <span class="tree-ops" @click.stop>
                  <button type="button" class="api-icon-sm" title="新增子接口" :disabled="disabled || busy" @click="emit('newCase', { collection_id: entry.col.id, folder_id: sub.folder.id })"><Plus :size="13" /></button>
                  <button type="button" class="api-icon-sm" title="重命名目录" :disabled="disabled || busy" @click="editing = { kind: 'folder', id: sub.folder.id, collection_id: entry.col.id, name: sub.folder.name }"><Pencil :size="12" /></button>
                  <button type="button" class="api-icon-sm api-danger" title="删除目录" :disabled="disabled || busy" @click="removeFolder(sub.folder.id, sub.folder.name)"><Trash2 :size="12" /></button>
                </span>
              </div>

              <div v-if="isOpen('f' + sub.folder.id)" class="tree-children">
                <div v-for="item in sub.cases" :key="item.id" class="tree-row" :class="{ active: activeCase === item.id }" @click="emit('select', item)">
                  <span class="method-badge" :data-method="item.request.method">{{ item.request.method }}</span>
                  <span class="tree-text" :title="item.name">{{ item.name }}</span>
                  <span class="tree-ops" @click.stop>
                    <button type="button" class="api-icon-sm" title="复制接口" :disabled="disabled || busy" @click="emit('duplicateCase', item)"><Copy :size="12" /></button>
                    <button type="button" class="api-icon-sm" title="重命名" :disabled="disabled || busy" @click="editing = { kind: 'case', item, name: item.name }"><Pencil :size="12" /></button>
                    <button type="button" class="api-icon-sm api-danger" title="删除接口" :disabled="disabled || busy" @click="emit('deleteCase', item)"><Trash2 :size="12" /></button>
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div v-if="uncategorized.length" style="margin-top:6px;">
          <div class="tree-row bold" @click="toggleKey('uncat')">
            <ChevronDown :size="13" class="chev" :class="{ shut: !isOpen('uncat') }" aria-hidden="true" />
            <FolderIcon :size="13" style="color:var(--subtle);flex-shrink:0;" aria-hidden="true" />
            <span class="tree-text">未归类 ({{ uncategorized.length }})</span>
          </div>
          <div v-if="isOpen('uncat')" class="tree-children">
            <div v-for="item in uncategorized" :key="item.id" class="tree-row" :class="{ active: activeCase === item.id }" @click="emit('select', item)">
              <span class="method-badge" :data-method="item.request.method">{{ item.request.method }}</span>
              <span class="tree-text" :title="item.name">{{ item.name }}</span>
              <span class="tree-ops" @click.stop>
                <button type="button" class="api-icon-sm" title="复制接口" :disabled="disabled || busy" @click="emit('duplicateCase', item)"><Copy :size="12" /></button>
                <button type="button" class="api-icon-sm" title="重命名" :disabled="disabled || busy" @click="editing = { kind: 'case', item, name: item.name }"><Pencil :size="12" /></button>
                <button type="button" class="api-icon-sm api-danger" title="删除接口" :disabled="disabled || busy" @click="emit('deleteCase', item)"><Trash2 :size="12" /></button>
              </span>
            </div>
          </div>
        </div>

        <div v-if="!treeCollections.length && !uncategorized.length" class="wb-empty">
          <strong>{{ keyword ? '未找到匹配接口' : '暂无保存的接口' }}</strong>
          <p>点击上方「+ 接口」或「+ 集合」开始创建。</p>
        </div>
      </template>

      <template v-else>
        <button v-for="run in visibleRuns" :key="run.id" type="button" class="history-card" @click="emit('openRun', run)">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;">
            <strong class="tree-text" style="font-size:12.5px;">#{{ run.id }} {{ run.name }}</strong>
            <span class="api-pill" :class="runPillTone(run.status)" style="font-size:10.5px;">{{ outcomeLabels[run.status] }}</span>
          </div>
          <div style="display:flex;justify-content:space-between;font-size:11px;color:var(--subtle);">
            <span>{{ run.steps[0]?.result.status_code ? 'HTTP ' + run.steps[0].result.status_code : '无状态码' }} · {{ run.steps[0]?.result.duration_ms ?? 0 }} ms</span>
            <span>{{ timeLabel(run.created_at) }}</span>
          </div>
        </button>
        <div v-if="!visibleRuns.length" class="wb-empty">
          <strong>暂无请求历史</strong>
          <p>在右侧点击「发送」调试后会自动记录在这里。</p>
        </div>
      </template>
    </div>
  </aside>
</template>