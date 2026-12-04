<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'

const props = defineProps<{ modelValue: string }>()
const emit = defineEmits<{ 'update:modelValue': [value: string]; selection: [value: string]; execute: [selection: boolean] }>()
const input = ref<HTMLTextAreaElement>()
const gutter = ref<HTMLElement>()
const numbers = computed(() => props.modelValue.split('\n').map((_, index) => index + 1).join('\n'))

function rememberSelection() {
  const element = input.value
  if (element) emit('selection', element.value.slice(element.selectionStart, element.selectionEnd))
}

function onInput(event: Event) {
  emit('update:modelValue', (event.target as HTMLTextAreaElement).value)
  rememberSelection()
}

function scroll() {
  if (gutter.value && input.value) gutter.value.scrollTop = input.value.scrollTop
}

function shortcuts(event: KeyboardEvent) {
  if (event.key !== 'Enter' || !(event.ctrlKey || event.metaKey)) return
  event.preventDefault()
  rememberSelection()
  emit('execute', event.shiftKey)
}

watch(() => props.modelValue, async () => {
  await nextTick()
  rememberSelection()
})
</script>

<template>
  <div class="wb-sql-editor-frame">
    <pre ref="gutter" class="wb-sql-line-numbers mono" aria-hidden="true">{{ numbers }}</pre>
    <textarea ref="input" class="wb-sql-native-editor mono" aria-label="SQL 语句" :value="modelValue"
      maxlength="200000" spellcheck="false" wrap="off" placeholder="输入 MySQL 语句，或使用 AI 生成…"
      @input="onInput" @select="rememberSelection" @keyup="rememberSelection" @pointerup="rememberSelection"
      @focus="rememberSelection" @scroll="scroll" @keydown="shortcuts"></textarea>
  </div>
</template>
