import { createApp, defineComponent, h } from 'vue'
import type { Component } from 'vue'
import { createRouter, createWebHistory, RouterLink } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'
import 'element-plus/theme-chalk/dark/css-vars.css'
import '../../frontend/src/shared/style.css'
import PendingPage from '../../frontend/src/shared/PendingPage.vue'
import App from './App.vue'
import OverviewPage from './OverviewPage.vue'
import UsersPage from './UsersPage.vue'
import { navigation } from './navigation'

const UnmatchedPage = defineComponent({
  setup: () => () => h('section', { class: 'page-heading' }, [
    h('h1', '页面未找到'),
    h(RouterLink, { to: '/overview' }, { default: () => '返回管理总览' }),
  ]),
})

const implementedPages: Record<string, Component> = { '/overview': OverviewPage, '/users': UsersPage }

const pages: RouteRecordRaw[] = navigation.flatMap(group => group.items).map(item => ({
  path: item.path,
  meta: { title: item.title },
  component: implementedPages[item.path] ?? defineComponent({ setup: () => () => h(PendingPage, { item }) }),
}))

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/overview' },
    { path: '/login', meta: { public: true, title: '登录管理后台' }, component: UnmatchedPage },
    ...pages,
    { path: '/:pathMatch(.*)*', component: UnmatchedPage },
  ],
  scrollBehavior: () => ({ top: 0 }),
})

router.afterEach(to => { document.title = `${to.meta.title ?? '页面未找到'} · TestFusion AI 管理后台` })
const app = createApp(App).use(router)
void router.isReady().then(() => app.mount('#app'))
