<script setup lang="ts">
import { Moon, Sun } from '@lucide/vue'
import { theme, toggleTheme } from './theme'
</script>

<template>
  <button class="icon-button" type="button"
    :title="theme === 'light' ? '切换深色主题' : '切换浅色主题'"
    :aria-label="theme === 'light' ? '切换深色主题' : '切换浅色主题'" @click="toggleTheme">
    <Moon v-if="theme === 'light'" :size="17" aria-hidden="true" />
    <Sun v-else :size="17" aria-hidden="true" />
  </button>
</template>
