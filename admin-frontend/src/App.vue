<script setup lang="ts">
import { ref } from 'vue'
import { ArrowUpRight } from '@lucide/vue'
import { useRoute, useRouter } from 'vue-router'
import AppShell from '../../frontend/src/shared/AppShell.vue'
import AuthPage from '../../frontend/src/shared/AuthPage.vue'
import SessionGate from '../../frontend/src/shared/SessionGate.vue'
import StatusMessage from '../../frontend/src/shared/StatusMessage.vue'
import { account, describeError, signOut } from '../../frontend/src/shared/session'
import { useSessionGate } from '../../frontend/src/shared/useSessionGate'
import { navigation } from './navigation'

const route = useRoute()
const router = useRouter()
const { checking, failure, verify } = useSessionGate('/overview')
const denied = ref(false)
const exiting = ref(false)
const exitError = ref('')
const userAddress = import.meta.env.VITE_TESTFUSION_USER_URL || 'http://127.0.0.1:5173'

async function switchAccount() {
  exitError.value = ''
  exiting.value = true
  try {
    await signOut()
    denied.value = false
    await router.replace('/login')
  } catch (error) {
    exitError.value = describeError(error)
  } finally {
    exiting.value = false
  }
}
</script>

<template>
  <SessionGate v-if="checking" title="正在连接管理后台" message="正在检查登录状态…" loading />
  <SessionGate v-else-if="failure" title="暂时无法访问管理后台" :message="failure" retry @retry="verify" />
  <AuthPage v-else-if="route.meta.public" mode="login" admin @authenticated="router.replace('/overview')" />
  <SessionGate v-else-if="account && (denied || !account.roles.includes('admin'))" title="无管理权限"
    message="当前账号无法访问管理后台。请使用系统管理员账号。">
    <StatusMessage :message="exitError" />
    <div class="gate-buttons">
      <a class="button secondary" :href="userAddress">返回工作台 <ArrowUpRight :size="15" aria-hidden="true" /></a>
      <button class="button primary" :disabled="exiting" type="button" @click="switchAccount">退出并切换账号</button>
    </div>
  </SessionGate>
  <AppShell v-else-if="account && !route.meta.public" :groups="navigation" admin>
    <RouterView @forbidden="denied = true" @unauthenticated="verify" />
  </AppShell>
</template>
