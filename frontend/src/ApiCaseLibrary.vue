<script setup lang="ts">
import { computed, ref } from 'vue'
import { Folder as FolderIcon, FolderPlus, Plus, Search } from '@lucide/vue'
import { describeError } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'
import { apiWrite, outcomeLabels, type ApiCase, type Library } from './apiWorkspace'

type Location = { collection_id: number | null; folder_id: number | null }
type EditItem = { kind: 'collections' | 'folders'; id?: number; name: string; collection_id?: number }
const props = defineProps<{ library: Library; cases: ApiCase[]; activeCase?: number; disabled: boolean }>()
const emit = defineEmits<{
  select: [item: ApiCase]; newCase: [location: Location]; refresh: []; export: [scope: { collection_id: number }]
}>()
const selection = ref('all')
const search = ref('')
const editing = ref<EditItem>()
const busy = ref(false)
const error = ref('')
const choices = computed(() => {
  const list = [
    { key: 'all', name: '全部用例', collectionId: null as number | null, folderId: null as number | null },
    { key: 'other', name: '未归类', collectionId: null, folderId: null },
  ]
  for (const collection of props.library.collections) {
    list.push({ key: 'c' + collection.id, name: collection.name, collectionId: collection.id, folderId: null })
    for (const folder of props.library.folders.filter(item => item.collection_id === collection.id)) {
      list.push({ key: 'f' + folder.id, name: folder.name, collectionId: collection.id, folderId: folder.id })
    }
  }
  return list
})
const selected = computed(() => choices.value.find(item => item.key === selection.value) ?? choices.value[0]!)
const visibleCases = computed(() => {
  const value = search.value.trim().toLowerCase()
  return props.cases.filter(item => {
    const location = selected.value
    const matchesScope = location.key === 'all' || (
      item.collection_id === location.collectionId && (location.folderId === null || item.folder_id === location.folderId)
    )
    return matchesScope && (!value || (item.name + ' ' + item.request.method + ' ' + item.request.path).toLowerCase().includes(value))
  })
})

function openNewFolder() {
  if (selected.value.collectionId !== null) {
    editing.value = { kind: 'folders', name: '', collection_id: selected.value.collectionId }
  }
}

function rename() {
  const item = selected.value
  if (item.collectionId !== null) {
    editing.value = { kind: item.folderId === null ? 'collections' : 'folders', name: item.name,
      id: item.folderId ?? item.collectionId, collection_id: item.collectionId }
  }
}

async function save() {
  const item = editing.value
  if (!item?.name.trim()) return
  busy.value = true
  error.value = ''
  try {
    const resource = '/' + item.kind + (item.id ? '/' + item.id : '')
    const payload = { name: item.name.trim(), ...(item.kind === 'folders' ? { collection_id: item.collection_id } : {}) }
    await apiWrite(resource, item.id ? 'PUT' : 'POST', payload)
    editing.value = undefined
    emit('refresh')
  } catch (failure) {
    error.value = describeError(failure)
  } finally {
    busy.value = false
  }
}

async function remove() {
  const item = selected.value
  if (item.collectionId === null || !window.confirm('删除「' + item.name + '」？该范围内的用例将保留。')) return
  busy.value = true
  error.value = ''
  try {
    await apiWrite(item.folderId ? '/folders/' + item.folderId : '/collections/' + item.collectionId, 'DELETE')
    selection.value = 'all'
    editing.value = undefined
    emit('refresh')
  } catch (failure) {
    error.value = describeError(failure)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <aside class="surface api-collection-access" aria-label="接口集合与用例">
    <div class="api-section-heading">
      <h2>接口用例</h2>
      <button type="button" class="icon-button" aria-label="新建接口用例" title="新建接口用例" :disabled="disabled"
        @click="emit('newCase', { collection_id: selected.collectionId, folder_id: selected.folderId })"><Plus :size="17" aria-hidden="true" /></button>
    </div>
    <label class="api-search"><Search :size="15" aria-hidden="true" /><input v-model="search" type="search" placeholder="搜索名称、方法或路径" aria-label="搜索接口用例"></label>
    <div class="api-collection-nav">
      <button v-for="item in choices" :key="item.key" type="button" :aria-pressed="selection === item.key"
        :disabled="disabled" :class="{ 'api-folder-choice': item.folderId !== null }" @click="selection = item.key">
        <FolderIcon v-if="item.collectionId !== null" :size="14" aria-hidden="true" /><span>{{ item.name }}</span>
      </button>
    </div>
    <div class="api-actions api-collection-actions">
      <button class="button secondary" type="button" :disabled="disabled || busy" @click="editing = { kind: 'collections', name: '' }"><FolderPlus :size="14" aria-hidden="true" /> 新建集合</button>
      <button v-if="selected.collectionId !== null" class="button secondary" type="button" :disabled="disabled || busy" @click="openNewFolder">新建目录</button>
    </div>
    <details v-if="selected.collectionId !== null">
      <summary>管理{{ selected.folderId ? '目录' : '集合' }}</summary>
      <div class="api-actions api-collection-actions">
        <button class="button secondary" type="button" :disabled="disabled || busy" @click="rename">重命名</button>
        <button v-if="selected.folderId === null" class="button secondary" type="button" :disabled="disabled || busy" @click="emit('export', { collection_id: selected.collectionId })">导出 Pytest</button>
        <button class="button secondary api-danger" type="button" :disabled="disabled || busy" @click="remove">删除</button>
      </div>
    </details>
    <form v-if="editing" class="api-stack" @submit.prevent="save">
      <label class="field">{{ editing.kind === 'collections' ? '集合名称' : '目录名称' }}<input v-model="editing.name" required maxlength="80" :disabled="busy"></label>
      <div class="api-actions">
        <button class="button primary" type="submit" :disabled="busy">保存</button>
        <button class="button secondary" type="button" :disabled="busy" @click="editing = undefined">取消</button>
      </div>
    </form>
    <StatusMessage :message="error" />
    <div class="api-collection-cases">
      <p v-if="!visibleCases.length" class="api-muted">{{ search ? '未找到匹配的用例。' : '这里还没有用例。' }}</p>
      <button v-for="item in visibleCases" :key="item.id" type="button" :aria-pressed="activeCase === item.id" :disabled="disabled" @click="emit('select', item)">
        <span class="api-case-line"><span class="api-method" :data-method="item.request.method">{{ item.request.method }}</span><strong>{{ item.name }}</strong></span>
        <span class="api-case-line api-muted"><span class="api-case-path">{{ item.request.path }}</span></span>
        <span class="api-muted">{{ item.last_status ? outcomeLabels[item.last_status] : '未执行' }}</span>
      </button>
    </div>
  </aside>
</template>
