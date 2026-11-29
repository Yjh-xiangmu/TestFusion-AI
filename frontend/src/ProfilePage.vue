<script setup lang="ts">
import { computed } from 'vue'
import { CalendarDays, Mail, Shield, UserRound } from '@lucide/vue'
import { account } from './shared/session'

const format = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const createdAt = computed(() => {
  const time = account.value?.created_at
  return time && !Number.isNaN(Date.parse(time)) ? format.format(new Date(time)) : '—'
})
</script>

<template>
  <header class="page-heading"><h1>个人中心</h1><p>查看当前登录账号的基本信息。</p></header>
  <section v-if="account" class="surface profile-card">
    <header>
      <span class="large-avatar" aria-hidden="true">{{ account.username.slice(0, 1).toUpperCase() }}</span>
      <div><h2>{{ account.username }}</h2><p>账号资料</p></div>
    </header>
    <dl>
      <div><dt><UserRound :size="16" aria-hidden="true" /> 用户名</dt><dd>{{ account.username }}</dd></div>
      <div><dt><Mail :size="16" aria-hidden="true" /> 邮箱</dt><dd>{{ account.email }}</dd></div>
      <div><dt><Shield :size="16" aria-hidden="true" /> 账号身份</dt><dd>{{ account.roles.map(role => role === 'admin' ? '系统管理员' : '成员').join('、') }}</dd></div>
      <div><dt><CalendarDays :size="16" aria-hidden="true" /> 注册时间</dt><dd><time :datetime="account.created_at">{{ createdAt }}</time></dd></div>
    </dl>
  </section>
</template>
