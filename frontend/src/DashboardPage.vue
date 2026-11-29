<script setup lang="ts">
import { FolderOpen, Inbox, RefreshCw } from '@lucide/vue'
import { onMounted, ref } from 'vue'
import { account, describeError, request } from './shared/session'
import StatusMessage from './shared/StatusMessage.vue'
import { overviewMetrics } from './navigation'

type ModuleKey = 'projects' | 'cases' | 'plans' | 'runs' | 'defects' | 'reports'
interface DashboardSummary { modules: Record<ModuleKey, 'unavailable'> }

const summary = ref<DashboardSummary>()
const loading = ref(true)
const error = ref('')

async function load() {
  loading.value = true
  error.value = ''
  try {
    summary.value = await request<DashboardSummary>('/dashboard/summary')
  } catch (failure) {
    summary.value = undefined
    error.value = describeError(failure)
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <header class="page-heading leading-heading">
    <div><h1>工作台</h1><p>欢迎回来，{{ account?.username }}。在这里查看你的测试工作概况。</p></div>
    <button class="button secondary" type="button" :disabled="loading" @click="load"><RefreshCw :size="15" :class="{ spinner: loading }" aria-hidden="true" /> 刷新</button>
  </header>
  <StatusMessage :message="error" />
  <div v-if="loading" class="page-loading" role="status">正在加载工作台…</div>
  <template v-else-if="summary">
    <section class="dashboard-banner">
      <div><h2>工作概览</h2><p>项目、测试用例、执行与缺陷数据随模块开放后显示。</p></div>
      <div class="banner-art" aria-hidden="true"><span></span><span></span><span></span></div>
    </section>
    <div class="metric-grid" aria-label="测试模块概览">
      <article v-for="metric in overviewMetrics" :key="metric.key" class="surface metric">
        <span class="metric-icon" :data-accent="metric.accent"><component :is="metric.icon" :size="19" :stroke-width="1.8" aria-hidden="true" /></span>
        <h2>{{ metric.title }}</h2>
        <p class="metric-empty" v-if="summary.modules[metric.key] === 'unavailable'">暂无数据</p>
      </article>
    </div>
    <div class="dashboard-panels">
      <section class="surface empty-panel">
        <header><h2>我的项目</h2><RouterLink to="/projects">项目管理</RouterLink></header>
        <div class="empty-panel-body"><FolderOpen :size="29" :stroke-width="1.4" aria-hidden="true" /><strong>暂无项目</strong><p>项目管理开放后，在这里查看你参与的项目。</p></div>
      </section>
      <section class="surface empty-panel">
        <header><h2>我的待办</h2><RouterLink to="/plans">测试计划</RouterLink></header>
        <div class="empty-panel-body"><Inbox :size="29" :stroke-width="1.4" aria-hidden="true" /><strong>暂无待办</strong><p>测试计划开放后，在这里查看分配给你的任务。</p></div>
      </section>
    </div>
  </template>
</template>
