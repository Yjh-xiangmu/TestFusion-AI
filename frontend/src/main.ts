import { createApp, defineComponent, h, type Component } from 'vue'
import { createRouter, createWebHistory, RouterLink } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'
import 'element-plus/theme-chalk/dark/css-vars.css'
import './shared/style.css'
import App from './App.vue'
import DashboardPage from './DashboardPage.vue'
import ProfilePage from './ProfilePage.vue'
import ApiTestPage from './ApiTestPage.vue'
import AiModelsPage from './AiModelsPage.vue'
import PendingPage from './shared/PendingPage.vue'
import { navigation } from './navigation'

const UnmatchedPage = defineComponent({
  setup: () => () => h('section', { class: 'page-heading' }, [
    h('h1', '页面未找到'),
    h(RouterLink, { to: '/dashboard' }, { default: () => '返回工作台' }),
  ]),
})

const implementedPages: Record<string, Component> = {
  '/dashboard': DashboardPage,
  '/profile': ProfilePage,
  '/api-tests': ApiTestPage,
  '/ai/models': AiModelsPage,
}

const pages: RouteRecordRaw[] = navigation.flatMap(group => group.items).map(item => ({
  path: item.path,
  meta: { title: item.title },
  component: implementedPages[item.path] ?? defineComponent({ setup: () => () => h(PendingPage, { item }) }),
}))

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/dashboard' },
    { path: '/login', meta: { public: true, title: '登录工作台' }, component: UnmatchedPage },
    { path: '/register', meta: { public: true, title: '创建账号' }, component: UnmatchedPage },
    ...pages,
    { path: '/:pathMatch(.*)*', component: UnmatchedPage },
  ],
  scrollBehavior: () => ({ top: 0 }),
})

router.afterEach(to => { document.title = `${to.meta.title ?? '页面未找到'} · TestFusion AI` })
const app = createApp(App).use(router)
void router.isReady().then(() => app.mount('#app'))
