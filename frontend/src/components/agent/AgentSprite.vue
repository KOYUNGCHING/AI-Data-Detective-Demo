<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useAgentDock } from '@/stores/agentDock'

/** The floating agent: drag to move, click (or Enter) to open / close the chat. */
const SIZE = 64
const DRAG_THRESHOLD = 5
const dock = useAgentDock()
const dragging = ref(false)
let start: { x: number; y: number; right: number; bottom: number; id: number } | null = null
let suppressClick = false

function down(e: PointerEvent) {
  if (e.button !== 0) return
  start = { x: e.clientX, y: e.clientY, right: dock.right, bottom: dock.bottom, id: e.pointerId }
  ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
}

function move(e: PointerEvent) {
  if (!start || e.pointerId !== start.id) return
  const dx = e.clientX - start.x
  const dy = e.clientY - start.y
  if (!dragging.value && Math.hypot(dx, dy) < DRAG_THRESHOLD) return
  dragging.value = true
  dock.right = start.right - dx
  dock.bottom = start.bottom - dy
  dock.clamp(SIZE)
}

function up(e: PointerEvent) {
  if (!start || e.pointerId !== start.id) return
  ;(e.currentTarget as HTMLElement).releasePointerCapture?.(e.pointerId)
  if (dragging.value) suppressClick = true // a drag ends with a click event; don't treat it as "open"
  dragging.value = false
  start = null
}

function click() {
  if (suppressClick) { suppressClick = false; return }
  dock.toggle()
}

function key(e: KeyboardEvent) {
  const step = e.shiftKey ? 64 : 16
  const moves: Record<string, [number, number]> = { ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] }
  if (moves[e.key]) {
    e.preventDefault()
    dock.right += moves[e.key][0]
    dock.bottom += moves[e.key][1]
    dock.clamp(SIZE)
  } else if (e.key === 'Escape' && dock.open) {
    dock.toggle(false)
  }
}

const onResize = () => dock.clamp(SIZE)
onMounted(() => { dock.clamp(SIZE); window.addEventListener('resize', onResize) })
onBeforeUnmount(() => window.removeEventListener('resize', onResize))
</script>

<template>
  <button
    type="button"
    class="sprite fixed z-[60] touch-none select-none rounded-full"
    :class="{ 'is-dragging': dragging, 'is-busy': dock.busy, 'is-open': dock.open }"
    :style="{ right: `${dock.right}px`, bottom: `${dock.bottom}px`, width: `${SIZE}px`, height: `${SIZE}px` }"
    :aria-expanded="dock.open"
    aria-controls="agent-panel"
    :aria-label="`AI 偵探助手${dock.busy ? '（工作中）' : ''}${dock.attention === 'approval' ? '（等待你核准）' : dock.attention === 'unread' ? '（有新回覆）' : ''}。點一下開關對話；拖曳或用方向鍵移動`"
    :title="dock.open ? '點我收起對話' : '點我問問題（可拖曳）'"
    @pointerdown="down" @pointermove="move" @pointerup="up" @pointercancel="up"
    @click="click" @keydown="key"
  >
    <!-- Line-art robot (geometry only): rounded-square head, antenna, dot eyes, flat mouth.
         When the chat is open the eyes become squinting lines (^ ^ → — —). -->
    <svg class="body" viewBox="0 0 64 64" width="64" height="64" aria-hidden="true">
      <ellipse class="shadow" cx="32" cy="60" rx="14" ry="2.4" fill="var(--shadow)" opacity=".7" />
      <g class="float" fill="none" stroke="var(--robot-line)" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round">
        <line x1="32" y1="21" x2="32" y2="13" />
        <circle class="spark" cx="32" cy="10" r="2.9" fill="var(--robot-line)" stroke="none" />
        <rect x="13.5" y="21" width="37" height="32" rx="8" fill="var(--robot-face)" />
        <g v-if="!dock.open" class="eyes" fill="var(--robot-line)" stroke="none">
          <circle class="eye" cx="25" cy="34.5" r="2.9" />
          <circle class="eye" cx="39" cy="34.5" r="2.9" />
        </g>
        <g v-else class="squint" stroke-width="2.8">
          <line x1="21.5" y1="34.5" x2="28.5" y2="34.5" />
          <line x1="35.5" y1="34.5" x2="42.5" y2="34.5" />
        </g>
        <line class="mouth" x1="28" y1="44" x2="36" y2="44" stroke-width="2.8" />
      </g>
    </svg>
    <span v-if="dock.attention === 'approval'" class="badge badge-approval" aria-hidden="true">!</span>
    <span v-else-if="dock.attention === 'unread'" class="badge badge-unread" aria-hidden="true" />
  </button>
</template>

<style scoped>
.sprite { --robot-line: color-mix(in oklab, var(--color-fg) 78%, var(--color-evidence)); --robot-face: var(--color-panel); cursor: grab; background: transparent; border: 0; padding: 0; filter: drop-shadow(0 6px 14px var(--shadow)); transition: transform .15s ease; }
.sprite:hover, .sprite.is-open { --robot-line: var(--color-evidence); }
.sprite:hover { transform: scale(1.06); }
.sprite.is-dragging { cursor: grabbing; transform: scale(1.1); }
.sprite.is-open .body { filter: drop-shadow(0 0 6px var(--color-evidence-soft)); }
.body { display: block; overflow: visible; }

.float { animation: float 3.2s ease-in-out infinite; transform-origin: 32px 32px; }
.is-dragging .float { animation: none; }
.eyes { animation: blink 5s infinite; transform-origin: 32px 34.5px; }
.is-busy .eyes { animation: look 1.6s ease-in-out infinite; }
.is-busy .spark { animation: spark .9s ease-in-out infinite; transform-origin: 32px 10px; }
.squint { animation: squint .18s ease-out; transform-origin: 32px 34.5px; }

@keyframes float { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(-3px); } }
@keyframes blink { 0%, 94%, 100% { transform: scaleY(1); } 96% { transform: scaleY(.1); } }
@keyframes look { 0%, 100% { transform: translateX(-1.6px); } 50% { transform: translateX(1.6px); } }
@keyframes spark { 0%, 100% { transform: scale(1); opacity: 1; } 50% { transform: scale(1.45); opacity: .55; } }
@keyframes squint { from { transform: scaleY(3); opacity: .4; } to { transform: scaleY(1); opacity: 1; } }

.badge { position: absolute; top: 2px; right: 2px; display: grid; place-items: center; border-radius: 999px; border: 2px solid var(--color-ink); }
.badge-approval { width: 20px; height: 20px; background: var(--color-evidence); color: var(--color-on-evidence); font-size: 12px; font-weight: 700; }
.badge-unread { width: 12px; height: 12px; background: var(--color-rose); }

@media (prefers-reduced-motion: reduce) {
  .float, .eyes, .is-busy .eyes, .is-busy .spark, .squint { animation: none; }
  .sprite { transition: none; }
}
</style>
