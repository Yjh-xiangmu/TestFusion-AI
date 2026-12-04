<script setup lang="ts">
import { computed, onMounted, reactive, ref, shallowRef } from 'vue'
import { X } from '@lucide/vue'
import { useApiConfirmation } from './apiConfirmation'
import { apiRead, apiWrite, projectDatabasePath, projectDatabaseWaitMs, type Collection, type ProjectDatabase, type ProjectDatabaseInput } from './apiWorkspace'
import { describeError } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'

const props = defineProps<{ project: Collection; insideSql: boolean }>()
const emit = defineEmits<{ close: []; changed: []; openSql: [] }>()
const confirm = useApiConfirmation()
const databases = shallowRef<ProjectDatabase[]>([])
const editingId = ref<number | null>()
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const notice = ref('')
const closeButton = ref<HTMLButtonElement>()
const empty = () => ({ name: '', host: '', port: 3306, database_name: '', username: '', password: '', description: '' })
const form = reactive(empty())
const canTest = computed(() => Boolean(form.host.trim() && form.username.trim()
  && Number.isInteger(form.port) && form.port >= 1 && form.port <= 65535 && (editingId.value !== null || form.password)))
const canSave = computed(() => canTest.value && Boolean(form.name.trim() && form.database_name.trim()))
const path = (id?: number) => projectDatabasePath(props.project.id, id)

async function load() {
  loading.value = true
  error.value = ''
  try {
    databases.value = await apiRead<ProjectDatabase[]>(path())
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    loading.value = false
  }
}

function begin(item?: ProjectDatabase) {
  editingId.value = item?.id ?? null
  Object.assign(form, item ? {
    name: item.name, host: item.host, port: item.port, database_name: item.database_name,
    username: item.username, password: '', description: item.description,
  } : empty())
  error.value = ''
  notice.value = ''
}

function end() {
  editingId.value = undefined
  Object.assign(form, empty())
  error.value = ''
  notice.value = ''
}

async function submit() {
  if (busy.value || !canSave.value || editingId.value === undefined) return
  busy.value = true
  error.value = ''
  notice.value = ''
  const id = editingId.value
  const details: ProjectDatabaseInput = { ...form, password: form.password || undefined }
  try {
    const saved = await apiWrite<ProjectDatabase>(path(id ?? undefined), id === null ? 'POST' : 'PUT', details)
    databases.value = id === null
      ? [...databases.value, saved]
      : databases.value.map(item => item.id === id ? saved : item)
    end()
    notice.value = '数据库连接已保存。'
    emit('changed')
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    busy.value = false
  }
}

async function check(item?: ProjectDatabase) {
  if (busy.value || !item && !canTest.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  const details = item ? { db_id: item.id } : {
    db_id: editingId.value ?? undefined, host: form.host, port: form.port, database_name: form.database_name.trim() || undefined,
    username: form.username, password: form.password || undefined,
  }
  try {
    const result = await apiWrite<{ connected: boolean; version: string }>(path() + '/test', 'POST', details, projectDatabaseWaitMs.connection)
    const serverOnly = !item && editingId.value === null && !form.database_name.trim()
    notice.value = (item ? item.name + ' · ' : '') + (serverOnly ? '服务器连接成功' : '连接成功') + '（MySQL ' + result.version + '）'
  } catch (cause) {
    error.value = (item ? item.name + ' · ' : '') + describeError(cause)
  } finally {
    busy.value = false
  }
}

async function remove(item: ProjectDatabase) {
  if (busy.value || !await confirm('删除「' + item.name + '」的连接配置？', '删除数据库连接')) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    await apiWrite<void>(path(item.id), 'DELETE')
    databases.value = databases.value.filter(database => database.id !== item.id)
    if (editingId.value === item.id) end()
    notice.value = '连接配置已删除。'
    emit('changed')
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    busy.value = false
  }
}

function close() {
  if (!busy.value) emit('close')
}

onMounted(() => {
  closeButton.value?.focus()
  void load()
})
</script>

<template>
  <div class="wb-modal-bg" @keydown.esc.stop="close">
    <section class="wb-modal md" role="dialog" aria-modal="true" aria-label="配置数据库">
      <header class="wb-modal-head">
        <div>
          <h2>配置数据库</h2>
          <p class="wb-modal-subtitle">项目 · {{ project.name }}</p>
        </div>
        <button ref="closeButton" class="api-icon-sm" type="button" aria-label="关闭配置数据库" :disabled="busy" @click="close">
          <X :size="16" />
        </button>
      </header>
      <div class="wb-modal-body">
        <div class="api-actions">
          <button class="btn primary sm" type="button" :disabled="busy || loading" @click="begin()">＋ 新增连接</button>
          <button v-if="!insideSql" class="btn secondary sm" type="button" :disabled="busy" @click="emit('openSql')">SQL 执行器</button>
        </div>
        <p v-if="loading" class="api-empty" role="status">正在加载数据库连接…</p>
        <div v-else-if="databases.length" class="wb-db-table-scroll">
          <table class="kv-table" aria-label="项目数据库连接">
            <thead><tr><th scope="col">连接名称</th><th scope="col">主机 / 数据库</th><th scope="col">操作</th></tr></thead>
            <tbody>
              <tr v-for="item in databases" :key="item.id">
                <td :title="item.description">{{ item.name }}</td>
                <td class="mono">{{ item.host }} · {{ item.port }} / {{ item.database_name }}</td>
                <td>
                  <div class="api-actions">
                    <button class="btn secondary sm" type="button" :disabled="busy" @click="check(item)">测试连接</button>
                    <button class="btn secondary sm" type="button" :disabled="busy" @click="begin(item)">编辑</button>
                    <button class="btn secondary sm api-danger" type="button" :disabled="busy" @click="remove(item)">删除</button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else-if="!error" class="api-empty">当前项目还没有数据库连接。</p>
        <button v-else-if="editingId === undefined" class="btn secondary sm api-fit" type="button" @click="load">刷新连接列表</button>

        <form v-if="editingId !== undefined" class="api-stack wb-db-form" @submit.prevent="submit">
          <div class="api-section-heading"><strong>{{ editingId === null ? '新增 MySQL 连接' : '编辑 MySQL 连接' }}</strong></div>
          <label class="field">连接名称
            <input v-model="form.name" class="input" maxlength="80" required :disabled="busy" placeholder="订单测试库">
          </label>
          <div class="wb-db-fields">
            <label class="field">主机地址
              <input v-model="form.host" class="input" maxlength="255" required :disabled="busy" placeholder="127.0.0.1">
            </label>
            <label class="field">端口
              <input v-model.number="form.port" class="input" type="number" min="1" max="65535" required :disabled="busy">
            </label>
          </div>
          <label class="field">数据库名
            <input v-model="form.database_name" class="input" maxlength="128" required :disabled="busy" placeholder="保存时必填">
          </label>
          <div class="wb-db-fields">
            <label class="field">用户名
              <input v-model="form.username" class="input" autocomplete="off" maxlength="128" required :disabled="busy">
            </label>
            <label class="field">密码
              <input v-model="form.password" class="input" type="password" autocomplete="new-password" maxlength="512"
                :required="editingId === null" :disabled="busy" :placeholder="editingId === null ? '输入 MySQL 密码' : '留空保留原密码'">
            </label>
          </div>
          <label class="field">备注（可选）
            <input v-model="form.description" class="input" maxlength="200" :disabled="busy">
          </label>
          <div class="api-actions">
            <button class="btn secondary sm" type="button" :disabled="busy || !canTest" @click="check()">测试连接</button>
            <button class="btn primary sm" type="submit" :disabled="busy || !canSave">保存连接</button>
            <button class="btn secondary sm" type="button" :disabled="busy" @click="end">取消</button>
          </div>
        </form>
        <p v-if="busy" class="wb-modal-subtitle" role="status">正在处理数据库连接…</p>
        <StatusMessage :message="error" />
        <StatusMessage :message="notice" tone="success" />
      </div>
    </section>
  </div>
</template>
