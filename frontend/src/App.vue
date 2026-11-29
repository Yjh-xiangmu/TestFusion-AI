<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router'
import AppShell from './shared/AppShell.vue'
import AuthPage from './shared/AuthPage.vue'
import SessionGate from './shared/SessionGate.vue'
import { account } from './shared/session'
import { useSessionGate } from './shared/useSessionGate'
import { navigation } from './navigation'

const route = useRoute()
const router = useRouter()
const { checking, failure, verify } = useSessionGate('/dashboard')
</script>

<template>
  <SessionGate v-if="checking" title="正在连接工作台" message="正在检查登录状态…" loading />
  <SessionGate v-else-if="failure" title="暂时无法访问工作台" :message="failure" retry @retry="verify" />
  <AuthPage v-else-if="route.meta.public" :key="route.path" :mode="route.path === '/register' ? 'register' : 'login'"
    :registered="route.query.registered === '1'" @authenticated="router.replace('/dashboard')"
    @registered="router.replace({ path: '/login', query: { registered: '1' } })" />
  <AppShell v-else-if="account && !route.meta.public" :groups="navigation"><RouterView /></AppShell>
</template>
