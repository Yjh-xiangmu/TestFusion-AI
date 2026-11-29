<script setup lang="ts">
import { Activity, Database, RefreshCw, Shield, Users } from '@lucide/vue'
import { onMounted, ref } from 'vue'
import { ApiError, describeError, request } from '../../frontend/src/shared/session'
import StatusMessage from '../../frontend/src/shared/StatusMessage.vue'

interface Overview {
  users: number
  administrators: number
  active_sessions: number
  database: 'ready'
}

const emit = defineEmits<{ forbidden: []; unauthenticated: [] }>()
const overview = ref<Overview>()
const loading = ref(true)
const error = ref('')
const figures = [
  { key: 'users', label: '用户数', icon: Users, accent: 'indigo' },
  { key: 'administrators', label: '管理员数', icon: Shield, accent: 'teal' },
  { key: 'active_sessions', label: '有效会话', icon: Activity, accent: 'blue' },
] as const

async function load() {
  loading.value = true
  error.value = ''
  try {
    overview.value = await request<Overview>('/admin/overview')
  } catch (failure) {
    overview.value = undefined
    if (failure instanceof ApiError && failure.status === 403) emit('forbidden')
    else if (failure instanceof ApiError && failure.status === 401) emit('unauthenticated')
    else error.value = describeError(failure)
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <header class="page-heading leading-heading">
    <div><h1>管理总览</h1><p>查看平台账号、有效会话和数据库状态。</p></div>
    <button class="button secondary" type="button" :disabled="loading" @click="load"><RefreshCw :size="15" :class="{ spinner: loading }" aria-hidden="true" /> 刷新</button>
  </header>
  <StatusMessage :message="error" />
  <div v-if="loading" class="page-loading" role="status">正在加载管理总览…</div>
  <template v-else-if="overview">
    <div class="metric-grid admin-metrics" aria-label="平台数据">
      <article v-for="item in figures" :key="item.key" class="surface metric">
        <span class="metric-icon" :data-accent="item.accent"><component :is="item.icon" :size="19" aria-hidden="true" /></span>
        <h2>{{ item.label }}</h2><p class="metric-value" :data-stat="item.key">{{ overview[item.key] }}</p>
      </article>
    </div>
    <section class="surface database-panel">
      <header><h2>服务状态</h2></header>
      <div class="database-row">
        <span class="metric-icon" data-accent="teal"><Database :size="19" aria-hidden="true" /></span>
        <div><h3>专用 MySQL</h3><p>阶段 1 数据库</p></div>
        <span v-if="overview.database === 'ready'" class="status-pill"><span aria-hidden="true"></span>已连接</span>
      </div>
    </section>
  </template>
</template>
