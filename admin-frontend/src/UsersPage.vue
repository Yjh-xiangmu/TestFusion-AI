<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { Search, UserPlus } from '@lucide/vue'
import { account, ApiError, describeError, request } from '../../frontend/src/shared/session'
import type { Account } from '../../frontend/src/shared/session'
import StatusMessage from '../../frontend/src/shared/StatusMessage.vue'

interface DirectoryAccount extends Account {
  status: string
}

interface UserPage {
  items: DirectoryAccount[]
  total: number
  page: number
  page_size: number
}

type UserAction = { kind: 'create' } | { kind: 'reset'; user: DirectoryAccount }

const emit = defineEmits<{ forbidden: []; unauthenticated: [] }>()
const result = ref<UserPage>()
const loading = ref(true)
const error = ref('')
const search = ref('')
const appliedSearch = ref('')
const page = ref(1)
const pageSize = 20
const totalPages = computed(() => Math.max(1, Math.ceil((result.value?.total ?? 0) / pageSize)))
const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const statusLabels: Record<string, string> = { active: '正常', disabled: '已停用' }
const dialog = ref<HTMLDialogElement>()
const action = ref<UserAction | null>(null)
const username = ref('')
const email = ref('')
const password = ref('')
const confirmation = ref('')
const submitting = ref(false)
const formError = ref('')
const notice = ref('')
const usernamePattern = String.raw`[a-zA-Z0-9][a-zA-Z0-9_.\-]{2,31}`

function handleAccessError(error: unknown): boolean {
  if (error instanceof ApiError && error.code === 'ADMIN_REQUIRED') {
    emit('forbidden')
    return true
  }
  if (error instanceof ApiError && error.status === 401) {
    emit('unauthenticated')
    return true
  }
  return false
}

async function load(targetPage = page.value) {
  loading.value = true
  error.value = ''
  page.value = targetPage
  const query = new URLSearchParams({ page: String(targetPage), page_size: String(pageSize) })
  if (appliedSearch.value) query.set('q', appliedSearch.value)
  try {
    result.value = await request<UserPage>(`/admin/users?${query}`)
  } catch (failure) {
    result.value = undefined
    if (!handleAccessError(failure)) error.value = describeError(failure)
  } finally {
    loading.value = false
  }
}

function submitSearch() {
  if (loading.value) return
  appliedSearch.value = search.value.trim()
  void load(1)
}

function clearSearch() {
  search.value = ''
  submitSearch()
}

function clearPasswords() {
  password.value = ''
  confirmation.value = ''
}

function clearDialog() {
  clearPasswords()
  username.value = ''
  email.value = ''
  formError.value = ''
  action.value = null
}

async function openDialog(nextAction: UserAction) {
  clearDialog()
  notice.value = ''
  action.value = nextAction
  await nextTick()
  dialog.value?.showModal()
}

function closeDialog() {
  if (!submitting.value) dialog.value?.close()
}

async function submitAction() {
  const currentAction = action.value
  if (!currentAction || submitting.value) return
  formError.value = ''
  const length = Array.from(password.value).length
  if (length < 12 || length > 128 || !password.value.trim()) {
    formError.value = '密码须包含 12–128 个字符，并且不能全为空白。'
  } else if (password.value !== confirmation.value) {
    formError.value = '两次输入的密码不一致。'
  }
  if (formError.value) {
    clearPasswords()
    return
  }

  const csrf = account.value?.csrf_token
  if (!csrf) {
    clearPasswords()
    emit('unauthenticated')
    return
  }
  const creating = currentAction.kind === 'create'
  const path = creating ? '/admin/users' : `/admin/users/${currentAction.user.id}/reset-password`
  const body = creating ? { username: username.value, email: email.value, password: password.value } : { password: password.value }
  submitting.value = true
  try {
    const created = await request<DirectoryAccount | undefined>(path, {
      method: 'POST', headers: { 'X-CSRF-Token': csrf }, body: JSON.stringify(body),
    })
    notice.value = created ? `已创建成员账号 ${created.username}。` : '密码已重置，现有会话已撤销。'
    dialog.value?.close()
    if (creating) void load(1)
  } catch (failure) {
    if (!handleAccessError(failure)) formError.value = describeError(failure)
  } finally {
    clearPasswords()
    submitting.value = false
  }
}

onMounted(() => load())
</script>

<template>
  <header class="page-heading leading-heading">
    <div><h1>用户与审核</h1><p>查看平台账号、创建成员和重置成员密码。注册审核待开发。</p></div>
    <button class="button primary" type="button" @click="openDialog({ kind: 'create' })"><UserPlus :size="16" aria-hidden="true" /> 新建用户</button>
  </header>
  <StatusMessage :message="notice" tone="success" />
  <section class="surface directory" aria-label="账号目录">
    <form class="directory-search" role="search" aria-label="搜索用户" @submit.prevent="submitSearch">
      <div class="field">
        <label for="user-search">用户名或邮箱</label>
        <input id="user-search" v-model="search" type="search" maxlength="254" autocomplete="off">
      </div>
      <button class="button primary" type="submit" :disabled="loading"><Search :size="15" aria-hidden="true" /> 搜索</button>
      <button v-if="search || appliedSearch" class="button secondary" type="button" :disabled="loading" @click="clearSearch">清除</button>
    </form>
    <div v-if="loading" class="directory-message" role="status">正在加载用户列表…</div>
    <div v-else-if="error" class="directory-message">
      <StatusMessage :message="error" />
      <button class="button secondary" type="button" @click="load()">重试</button>
    </div>
    <template v-else-if="result">
      <div v-if="result.items.length" class="table-scroll" tabindex="0" role="region" aria-label="用户列表区域">
        <table aria-label="用户列表">
          <thead><tr>
            <th scope="col">用户名</th><th scope="col">邮箱</th><th scope="col">角色</th>
            <th scope="col">账号状态</th><th scope="col">注册时间</th><th scope="col">操作</th>
          </tr></thead>
          <tbody>
            <tr v-for="user in result.items" :key="user.id">
              <th scope="row">{{ user.username }}</th>
              <td>{{ user.email }}</td>
              <td>{{ user.roles.map(role => role === 'admin' ? '系统管理员' : '成员').join('、') || '—' }}</td>
              <td>{{ statusLabels[user.status] ?? '未知状态' }}</td>
              <td><time :datetime="user.created_at">{{ dateFormat.format(new Date(user.created_at)) }}</time></td>
              <td>
                <button v-if="user.roles.includes('member') && !user.roles.includes('admin')" class="button secondary"
                  type="button" @click="openDialog({ kind: 'reset', user })">重置密码</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="directory-message" role="status">{{ appliedSearch ? '没有符合条件的用户' : '暂无用户' }}</div>
      <div v-if="result.total" class="directory-footer">
        <p role="status">共 {{ result.total }} 位用户 · 第 {{ result.page }} / {{ totalPages }} 页</p>
        <nav v-if="totalPages > 1" aria-label="用户列表分页">
          <button class="button secondary" type="button" :disabled="result.page <= 1" @click="load(result.page - 1)">上一页</button>
          <button class="button secondary" type="button" :disabled="result.page >= totalPages" @click="load(result.page + 1)">下一页</button>
        </nav>
      </div>
    </template>
  </section>
  <dialog ref="dialog" class="user-dialog" aria-labelledby="user-dialog-title" aria-describedby="user-dialog-description"
    @cancel.prevent="closeDialog" @close="clearDialog">
    <template v-if="action">
      <h2 id="user-dialog-title">{{ action.kind === 'create' ? '新建用户' : '重置密码' }}</h2>
      <p id="user-dialog-description" v-if="action.kind === 'create'">新账号将获得成员角色。</p>
      <p id="user-dialog-description" v-else>重置 {{ action.user.username }} 的密码会撤销其现有会话。该成员需使用新密码重新登录。</p>
      <StatusMessage :message="formError" />
      <form class="auth-form" :aria-busy="submitting" @submit.prevent="submitAction">
        <template v-if="action.kind === 'create'">
          <div class="field">
            <label for="new-user-username">用户名</label>
            <input id="new-user-username" v-model.trim="username" :pattern="usernamePattern" maxlength="32" autocomplete="off"
              aria-describedby="new-user-username-hint" :readonly="submitting" required autofocus>
            <small id="new-user-username-hint">使用 3–32 个英文字母、数字、下划线、句点或连字符，以字母或数字开头。</small>
          </div>
          <div class="field">
            <label for="new-user-email">邮箱</label>
            <input id="new-user-email" v-model.trim="email" type="email" maxlength="254" autocomplete="off" :readonly="submitting" required>
          </div>
        </template>
        <div class="field">
          <label for="new-user-password">{{ action.kind === 'create' ? '初始密码' : '新密码' }}</label>
          <input id="new-user-password" v-model="password" type="password" autocomplete="new-password" aria-describedby="new-user-password-hint"
            :readonly="submitting" :autofocus="action.kind === 'reset'" required>
          <small id="new-user-password-hint">密码长度为 12–128 个字符。</small>
        </div>
        <div class="field">
          <label for="new-user-confirmation">确认密码</label>
          <input id="new-user-confirmation" v-model="confirmation" type="password" autocomplete="new-password" :readonly="submitting" required>
        </div>
        <div class="dialog-actions">
          <button class="button secondary" type="button" :disabled="submitting" @click="closeDialog">取消</button>
          <button class="button primary" type="submit" :disabled="submitting">{{ action.kind === 'create' ? '创建用户' : '确认重置' }}</button>
        </div>
      </form>
    </template>
  </dialog>
</template>

<style scoped>
.directory { overflow: hidden; }
.directory-search, .directory-footer { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px; padding: 16px; }
.directory-search .field { width: min(100%, 270px); }
.directory-search input { height: 37px; }
.table-scroll { overflow-x: auto; }
.table-scroll:focus-visible { outline-offset: -3px; }
table { width: 100%; min-width: 570px; border-collapse: collapse; text-align: left; }
thead { background: var(--soft); color: var(--muted); }
td, th { padding: 12px 16px; border-top: 1px solid var(--line); overflow-wrap: anywhere; }
tbody th { font-weight: 650; }
.directory-message { padding: 18px 16px; border-top: 1px solid var(--line); color: var(--muted); }
.directory-footer { justify-content: space-between; align-items: center; border-top: 1px solid var(--line); color: var(--muted); }
.directory-footer nav { display: flex; gap: 8px; }
.user-dialog { width: min(450px, calc(100% - 28px)); max-height: calc(100dvh - 28px); padding: 22px; border: 1px solid var(--line); border-radius: 12px; background: var(--surface); color: var(--ink); }
.user-dialog::backdrop { background: rgb(9 12 30 / 53%); }
.user-dialog h2 { font-size: 20px; }
.user-dialog p { color: var(--muted); margin: 10px 0 17px; line-height: 1.5; }
.user-dialog .dialog-actions { margin-top: 0; }
</style>
