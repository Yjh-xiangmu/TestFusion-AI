<script setup lang="ts">
import { ref } from 'vue'
import type { VariableChoice } from './apiWorkspace'

defineProps<{ items: VariableChoice[]; label: string; disabled?: boolean }>()
const emit = defineEmits<{ insert: [name: string] }>()
const open = ref(false)

function leave(event: FocusEvent) {
  const root = event.currentTarget as HTMLElement
  if (!(event.relatedTarget instanceof Node) || !root.contains(event.relatedTarget)) open.value = false
}

function select(name: string) {
  open.value = false
  emit('insert', name)
}
</script>

<template>
  <div class="var-insert-wrap" @focusout="leave" @keydown.esc.stop="open = false">
    <button class="btn ghost xs" type="button" :aria-label="label" :aria-expanded="open" :disabled="disabled"
      @click="open = !open"><span v-pre>{{}}</span> 插入变量</button>
    <div v-if="open" class="var-dropdown open" role="group" :aria-label="label">
      <div class="wb-var-dropdown-title"><span>当前作用域可用变量</span><strong>{{ items.length }} 项</strong></div>
      <button v-for="item in items" :key="item.name" class="var-dd-item" type="button" @click="select(item.name)">
        <span class="wb-var-dd-name">
          <span class="scope-tag" :class="'sc-' + item.scope">{{ item.label }}</span>
          <strong class="mono" v-text="'{{' + item.name + '}}'"></strong>
          <span v-if="item.overrides" class="wb-override-note">覆盖{{ item.overrides }}同名</span>
        </span>
        <span class="mono wb-var-dd-example" :title="item.example">{{ item.example }}</span>
      </button>
      <p v-if="!items.length" class="api-muted wb-var-dropdown-title">当前作用域暂无变量。</p>
    </div>
  </div>
</template>
