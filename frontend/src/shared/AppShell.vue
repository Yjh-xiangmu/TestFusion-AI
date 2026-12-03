<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { ArrowUpRight, ChevronRight, LogOut, Menu, PanelLeftClose, PanelLeftOpen, X } from '@lucide/vue'
import { useRoute, useRouter } from 'vue-router'
import type { NavigationGroup } from './navigation'
import { account, describeError, signOut } from './session'
import BrandMark from './BrandMark.vue'
import StatusMessage from './StatusMessage.vue'
import ThemeButton from './ThemeButton.vue'

const props = defineProps<{ groups: NavigationGroup[]; admin?: boolean }>()
const route = useRoute()
const router = useRouter()
const collapsed = ref(false)
const mobileOpen = ref(false)
const confirming = ref<HTMLDialogElement>()
const busy = ref(false)
const failure = ref('')
const main = ref<HTMLElement>()
const sidebar = ref<HTMLElement>()
const mobileToggle = ref<HTMLButtonElement>()
const mobileClose = ref<HTMLButtonElement>()
const mobileViewport = window.matchMedia('(max-width: 700px)')
const isWorkbench = computed(() => route.path === '/api-tests')
const group = computed(() => props.groups.find(({ items }) => items.some(({ path }) => path === route.path)))
const title = computed(() => String(route.meta.title ?? '页面未找到'))
const initial = computed(() => account.value?.username.slice(0, 1).toUpperCase())
const userAddress = import.meta.env.VITE_TESTFUSION_USER_URL || 'http://127.0.0.1:5173'
const adminAddress = import.meta.env.VITE_TESTFUSION_ADMIN_URL || 'http://127.0.0.1:5174'
watch(() => route.fullPath, async () => {
  if (!mobileOpen.value) return
  closeNavigation(false)
  await nextTick()
  main.value?.focus()
})

function showCurrentLink() {
  sidebar.value?.querySelector('nav .nav-link[aria-current="page"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
}

function closeNavigation(restoreFocus = true) {
  if (!mobileOpen.value) return
  mobileOpen.value = false
  if (restoreFocus) void nextTick(() => mobileToggle.value?.focus())
}

async function openNavigation() {
  mobileOpen.value = true
  await nextTick()
  showCurrentLink()
  mobileClose.value?.focus()
}

function handleViewport(event: MediaQueryListEvent) {
  if (!event.matches) closeNavigation(false)
}

onMounted(() => {
  if (!mobileViewport.matches) showCurrentLink()
  mobileViewport.addEventListener('change', handleViewport)
})
onUnmounted(() => mobileViewport.removeEventListener('change', handleViewport))

function openLogout() {
  failure.value = ''
  confirming.value?.showModal()
}

async function logout() {
  failure.value = ''
  busy.value = true
  try {
    await signOut()
    confirming.value?.close()
    await router.replace('/login')
  } catch (error) {
    failure.value = describeError(error)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="app-shell" :class="{ 'nav-collapsed': collapsed, 'mobile-open': mobileOpen, 'admin-shell': admin, 'workbench-shell': isWorkbench }">
    <a class="skip-link" href="#main-content" @click.prevent="main?.focus()">跳到主要内容</a>
    <button v-if="mobileOpen" type="button" class="nav-scrim" aria-label="关闭导航" @click="closeNavigation()"></button>
    <aside ref="sidebar" class="sidebar" id="app-sidebar" @keydown.esc="closeNavigation()">
      <div class="sidebar-brand">
        <RouterLink class="brand-link" :to="admin ? '/overview' : '/dashboard'" aria-label="TestFusion AI 首页">
          <BrandMark />
          <span class="brand-text"><strong>TestFusion AI</strong><small>{{ admin ? '管理后台' : '测试工作台' }}</small></span>
        </RouterLink>
        <button ref="mobileClose" class="icon-button nav-mobile-close" type="button" aria-label="关闭导航面板" @click="closeNavigation()"><X :size="19" aria-hidden="true" /></button>
      </div>
      <nav aria-label="主导航">
        <div v-for="entry in groups" :key="entry.title" class="nav-group">
          <div class="nav-label">{{ entry.title }}</div>
          <RouterLink v-for="item in entry.items" :key="item.path" :to="item.path" class="nav-link"
            :class="{ 'active': route.path === item.path }"
            :title="collapsed ? item.title : undefined"
            :aria-label="item.title" :aria-current="route.path === item.path ? 'page' : undefined">
            <component :is="item.icon" :size="16" :stroke-width="1.75" aria-hidden="true" />
            <span>{{ item.title }}</span>
          </RouterLink>
        </div>
      </nav>
      <div class="sidebar-footer" v-if="admin || account?.roles.includes('admin')">
        <a class="nav-link" :href="admin ? userAddress : adminAddress"
          :aria-label="admin ? '打开测试工作台' : '打开管理后台'">
          <ArrowUpRight :size="16" aria-hidden="true" />
          <span>{{ admin ? '测试工作台' : '管理后台' }}</span>
        </a>
      </div>
    </aside>
    <div class="shell-content" :inert="mobileOpen">
      <header class="topbar">
        <div class="topbar-start">
          <button class="icon-button nav-desktop-toggle" type="button" aria-controls="app-sidebar"
            :aria-expanded="!collapsed" :aria-label="collapsed ? '展开导航' : '折叠导航'" @click="collapsed = !collapsed">
            <PanelLeftOpen v-if="collapsed" :size="19" aria-hidden="true" />
            <PanelLeftClose v-else :size="19" aria-hidden="true" />
          </button>
          <button ref="mobileToggle" class="icon-button nav-mobile-toggle" type="button" aria-controls="app-sidebar"
            :aria-expanded="mobileOpen" aria-label="打开导航" @click="openNavigation"><Menu :size="20" aria-hidden="true" /></button>
          <nav class="breadcrumbs" aria-label="当前位置">
            <span>{{ group?.title ?? (admin ? '管理后台' : '测试工作台') }}</span>
            <ChevronRight :size="14" aria-hidden="true" />
            <span aria-current="page">{{ title }}</span>
          </nav>
        </div>
        <div class="topbar-actions">
          <ThemeButton />
          <span class="topbar-divider" aria-hidden="true"></span>
          <RouterLink v-if="!admin" to="/profile" class="account-link" aria-label="打开个人中心">
            <span class="small-avatar" aria-hidden="true">{{ initial }}</span>
            <span class="account-name">{{ account?.username }}</span>
          </RouterLink>
          <span v-else class="account-link">
            <span class="small-avatar" aria-hidden="true">{{ initial }}</span>
            <span class="account-name">{{ account?.username }}</span>
          </span>
          <button class="icon-button" type="button" title="退出登录" aria-label="退出登录" @click="openLogout"><LogOut :size="17" aria-hidden="true" /></button>
        </div>
      </header>
      <main id="main-content" ref="main" tabindex="-1" class="page-content" :class="{ 'page-content-workbench': isWorkbench }"><slot /></main>
    </div>
    <dialog ref="confirming" class="logout-dialog" aria-labelledby="exit-title" @cancel.prevent="!busy && confirming?.close()">
      <h2 id="exit-title">退出登录</h2>
      <p>退出后需要重新登录才能访问平台。</p>
      <StatusMessage :message="failure" />
      <div class="dialog-actions">
        <button class="button secondary" type="button" autofocus :disabled="busy" @click="confirming?.close()">取消</button>
        <button class="button primary" type="button" :disabled="busy" @click="logout">确认退出</button>
      </div>
    </dialog>
  </div>
</template>