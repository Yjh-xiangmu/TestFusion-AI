<script setup lang="ts">
import { ElAlert } from 'element-plus'
import 'element-plus/es/components/alert/style/css'

defineProps<{ message: string; tone?: 'error' | 'success' }>()
</script>

<template>
  <ElAlert v-if="message" :title="message" :type="tone ?? 'error'" :closable="false" show-icon />
</template>
