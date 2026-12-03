<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

const props = withDefaults(defineProps<{
  storageKey: string; initial: number; minimum: number; maximum: number; label: string
  unit?: 'px' | '%'; stacked?: boolean
}>(), { unit: '%', stacked: false })

const container = ref<HTMLElement>()
const size = ref(props.initial)
const dragging = ref(false)
const pointer = ref<number>()
const width = computed(() => size.value + props.unit)
const clamp = (value: number) => Math.round(Math.max(props.minimum, Math.min(props.maximum, value)))
const storageId = () => 'testfusion.api-workbench.split.' + props.storageKey

onMounted(() => {
  try {
    const value = localStorage.getItem(storageId())
    if (value !== null && Number.isFinite(Number(value))) size.value = clamp(Number(value))
  } catch { /* 存储不可用时保留默认宽度 */ }
})

function save() {
  try { localStorage.setItem(storageId(), String(size.value)) } catch { /* 忽略本地存储异常 */ }
}

function reset() {
  size.value = props.initial
  save()
}

function begin(event: PointerEvent) {
  if (event.button !== 0 || pointer.value !== undefined) return
  event.preventDefault()
  pointer.value = event.pointerId
  dragging.value = true
  ;(event.currentTarget as HTMLElement).setPointerCapture(event.pointerId)
}

function update(event: PointerEvent) {
  if (pointer.value !== event.pointerId || !container.value) return
  const bounds = container.value.getBoundingClientRect()
  const offset = event.clientX - bounds.left
  size.value = clamp(props.unit === 'px' ? offset : offset * 100 / bounds.width)
}

function finish() {
  if (pointer.value === undefined) return
  pointer.value = undefined
  dragging.value = false
  save()
}

function keyboard(event: KeyboardEvent) {
  if (event.key === 'Home') {
    event.preventDefault()
    reset()
  } else if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
    event.preventDefault()
    const amount = props.unit === 'px' ? 12 : 2
    size.value = clamp(size.value + amount * (event.key === 'ArrowLeft' ? -1 : 1))
    save()
  }
}
</script>

<template>
  <div ref="container" class="wb-split" :class="{ stacked, dragging }" :style="{ '--wb-left': width }">
    <div class="wb-split-content"><slot name="left" /></div>
    <div v-if="!stacked" class="wb-divider" role="separator" aria-orientation="vertical" :aria-label="label"
      :aria-valuemin="minimum" :aria-valuemax="maximum" :aria-valuenow="size" tabindex="0"
      title="左右拖动调宽，双击恢复默认"
      @pointerdown="begin" @pointermove="update" @pointerup="finish" @pointercancel="finish"
      @lostpointercapture="finish" @dblclick="reset" @keydown="keyboard"></div>
    <div class="wb-split-content"><slot name="right" /></div>
  </div>
</template>

<style scoped>
.wb-split { display: grid; grid-template-columns: minmax(0, var(--wb-left)) 10px minmax(0, 1fr); min-width: 0; min-height: 0; }
.wb-split-content { min-width: 0; min-height: 0; display: flex; flex-direction: column; }
.wb-split.stacked { grid-template-columns: minmax(0, 1fr); gap: 8px; }
.wb-divider { position: relative; background: transparent; cursor: col-resize; touch-action: none; user-select: none; }
.wb-divider::before {
  content: ''; position: absolute; inset: 0 auto 0 50%; margin-block: auto; width: 3px; height: 42px;
  border-radius: 99px; background: var(--border-strong, #cbd5e1); transform: translateX(-50%);
  opacity: .72; transition: all .14s ease;
}
.wb-divider:is(:hover, :focus-visible)::before, .dragging > .wb-divider::before {
  width: 4px; height: 76px; background: var(--primary, #4f46e5); opacity: 1;
  box-shadow: 0 0 0 3px rgba(79, 70, 229, .14);
}
.wb-split.dragging { cursor: col-resize; user-select: none; }
@media (max-width: 920px) {
  .wb-split { grid-template-columns: minmax(0, 1fr); gap: 8px; }
  .wb-divider { display: none; }
}
</style>