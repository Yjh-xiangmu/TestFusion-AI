<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { Database, Maximize2, Minimize2, Minus, X } from '@lucide/vue'

type WindowMode = 'open' | 'minimized' | 'closed'
type Handle = 'move' | 'width' | 'height' | 'corner'
type Position = { left: number; top: number; width: number; height: number }
const props = defineProps<{ projectName: string; mode: WindowMode }>()
const emit = defineEmits<{ change: [mode: WindowMode] }>()
const frame = ref<HTMLElement>()
const dock = ref<HTMLButtonElement>()
const maximized = ref(false)
const moving = ref(false)
const edge = 10

function fit(position: Position): Position {
  const maxWidth = Math.max(1, window.innerWidth - edge * 2)
  const maxHeight = Math.max(1, window.innerHeight - edge * 2)
  const width = Math.min(maxWidth, Math.max(Math.min(620, maxWidth), position.width))
  const height = Math.min(maxHeight, Math.max(Math.min(420, maxHeight), position.height))
  return {
    width, height,
    left: Math.max(edge, Math.min(window.innerWidth - width - edge, position.left)),
    top: Math.max(edge, Math.min(window.innerHeight - height - edge, position.top)),
  }
}

const placement = shallowRef(fit({
  left: Math.max(edge, window.innerWidth - 1120 - 34), top: 88,
  width: Math.min(1120, window.innerWidth - 34), height: Math.min(726, window.innerHeight - 108),
}))
const css = computed(() => Object.fromEntries(
  Object.entries(placement.value).map(([key, value]) => [key, value + 'px']),
))
let active: { handle: Handle; pointerId: number; x: number; y: number; from: Position } | undefined

function clamp() {
  placement.value = fit(placement.value)
}

function begin(event: PointerEvent, handle: Handle) {
  if (event.button !== 0 || maximized.value || active) return
  if (handle === 'move' && (event.target as HTMLElement).closest('button')) return
  const target = event.currentTarget as HTMLElement
  target.setPointerCapture(event.pointerId)
  active = { handle, pointerId: event.pointerId, x: event.clientX, y: event.clientY, from: placement.value }
  moving.value = true
  event.preventDefault()
}

function adjust(from: Position, handle: Handle, dx: number, dy: number) {
  const next = { ...from }
  if (handle === 'move') {
    next.left += dx
    next.top += dy
  } else {
    if (handle !== 'height') next.width = Math.min(window.innerWidth - next.left - edge, next.width + dx)
    if (handle !== 'width') next.height = Math.min(window.innerHeight - next.top - edge, next.height + dy)
  }
  placement.value = fit(next)
}

function move(event: PointerEvent) {
  if (active?.pointerId !== event.pointerId) return
  adjust(active.from, active.handle, event.clientX - active.x, event.clientY - active.y)
}

function stop(event: PointerEvent) {
  if (active?.pointerId !== event.pointerId) return
  active = undefined
  moving.value = false
}

function adjustWithKeys(event: KeyboardEvent, handle: Handle) {
  if (maximized.value) return
  const offsets: Record<string, [number, number]> = {
    ArrowLeft: [-16, 0], ArrowRight: [16, 0], ArrowUp: [0, -16], ArrowDown: [0, 16],
  }
  const offset = offsets[event.key]
  if (!offset) return
  event.preventDefault()
  adjust(placement.value, handle, ...offset)
}

async function focusWindow() {
  await nextTick()
  if (props.mode === 'open') frame.value?.focus({ preventScroll: true })
  if (props.mode === 'minimized') dock.value?.focus({ preventScroll: true })
}

watch(() => props.mode, () => { void focusWindow() })
onMounted(() => {
  window.addEventListener('resize', clamp)
  void focusWindow()
})
onUnmounted(() => window.removeEventListener('resize', clamp))
</script>

<template>
  <section v-show="mode === 'open'" ref="frame" class="wb-sql-window" :class="{ maximized, moving }" :style="css"
    role="dialog" aria-modal="false" aria-label="SQL 执行器" tabindex="-1" @pointermove="move" @pointerup="stop"
    @pointercancel="stop" @lostpointercapture="stop">
    <header class="wb-sql-titlebar" @pointerdown="begin($event, 'move')">
      <div class="wb-sql-title" tabindex="0" aria-label="SQL 执行器标题栏，方向键移动窗口" @keydown="adjustWithKeys($event, 'move')">
        <span class="wb-sql-title-icon"><Database :size="17" aria-hidden="true" /></span>
        <div><h2>SQL 执行器</h2><span>{{ projectName }}</span></div>
      </div>
      <div class="wb-sql-window-actions">
        <button class="icon-btn" type="button" aria-label="最小化 SQL 执行器" title="最小化" @click="emit('change', 'minimized')">
          <Minus :size="17" />
        </button>
        <button class="icon-btn" type="button" :aria-label="maximized ? '还原窗口大小' : '最大化窗口'"
          :title="maximized ? '还原窗口大小' : '最大化'" @click="maximized = !maximized">
          <Minimize2 v-if="maximized" :size="15" /><Maximize2 v-else :size="15" />
        </button>
        <button class="icon-btn" type="button" aria-label="关闭 SQL 执行器" title="关闭" @click="emit('change', 'closed')">
          <X :size="17" />
        </button>
      </div>
    </header>
    <div class="wb-sql-window-content"><slot /></div>
    <span v-if="!maximized" class="wb-sql-resize wb-sql-resize-right" aria-hidden="true" @pointerdown="begin($event, 'width')"></span>
    <span v-if="!maximized" class="wb-sql-resize wb-sql-resize-bottom" aria-hidden="true" @pointerdown="begin($event, 'height')"></span>
    <button v-if="!maximized" class="wb-sql-resize wb-sql-resize-corner" type="button" aria-label="调整 SQL 窗口大小"
      title="拖动调整窗口大小，也可用方向键" @pointerdown="begin($event, 'corner')" @keydown="adjustWithKeys($event, 'corner')"></button>
  </section>
  <button v-if="mode === 'minimized'" ref="dock" class="btn secondary wb-sql-window-dock" type="button"
    aria-label="还原 SQL 执行器" @click="emit('change', 'open')">
    <Database :size="15" /><strong>SQL 执行器</strong><span>{{ projectName }}</span><Maximize2 :size="14" />
  </button>
</template>
