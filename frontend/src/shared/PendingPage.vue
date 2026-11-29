<script setup lang="ts">
import { CalendarClock } from '@lucide/vue'
import type { NavigationItem } from './navigation'

defineProps<{ item: NavigationItem }>()
</script>

<template>
  <header class="page-heading"><h1>{{ item.title }}</h1><p>{{ item.description }}</p></header>
  <section class="surface pending">
    <div class="pending-icon"><component :is="item.icon" :size="27" :stroke-width="1.7" aria-hidden="true" /></div>
    <h2>待开发</h2>
    <p class="pending-phase"><CalendarClock :size="16" aria-hidden="true" /> 计划在阶段 {{ item.phase }} 开放</p>
  </section>
</template>
