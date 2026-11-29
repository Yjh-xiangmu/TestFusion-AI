<script setup lang="ts">
import { LoaderCircle, RefreshCw, ShieldAlert } from '@lucide/vue'
import BrandMark from './BrandMark.vue'
import ThemeButton from './ThemeButton.vue'

defineProps<{ title: string; message: string; loading?: boolean; retry?: boolean }>()
defineEmits<{ retry: [] }>()
</script>

<template>
  <div class="gate">
    <div class="gate-header"><BrandMark /> <strong>TestFusion AI</strong><ThemeButton class="gate-theme" /></div>
    <main class="gate-card surface" :aria-busy="loading">
      <LoaderCircle v-if="loading" class="spinner gate-symbol" aria-hidden="true" />
      <ShieldAlert v-else class="gate-symbol" aria-hidden="true" />
      <h1>{{ title }}</h1>
      <p :role="loading ? 'status' : undefined">{{ message }}</p>
      <button v-if="retry" type="button" class="button primary" @click="$emit('retry')"><RefreshCw :size="16" /> 重试</button>
      <slot />
    </main>
  </div>
</template>
