<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { TimelineRow } from '@/composables/useAgentRun'

/** "執行中 N 個步驟" — which LangGraph node is running, what it is doing and how long each step took. */
const props = defineProps<{ rows: TimelineRow[]; live?: boolean; failed?: boolean }>()
const open = ref(!!props.live)
const now = ref(Date.now() / 1000)
let timer: ReturnType<typeof setInterval> | null = null

// while running, tick once a second so the running row shows elapsed time
watch(() => props.live, live => {
  if (live && !timer) timer = setInterval(() => { now.value = Date.now() / 1000 }, 1000)
  if (!live && timer) { clearInterval(timer); timer = null }
  if (live) open.value = true
}, { immediate: true })
onBeforeUnmount(() => { if (timer) clearInterval(timer) })

const running = computed(() => props.rows.some(r => r.status === 'running'))
const waiting = computed(() => props.rows.some(r => r.status === 'waiting') && !running.value)
const totalMs = computed(() => {
  const first = props.rows[0]?.ts
  const last = props.rows[props.rows.length - 1]
  if (first && last?.ts !== undefined && last.duration_ms !== undefined) return (last.ts - first) * 1000 + last.duration_ms
  return props.rows.reduce((a, r) => a + (r.duration_ms ?? 0), 0)
})

function fmt(ms: number) { return ms < 1000 ? `${Math.round(ms)} ms` : ms < 60_000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.floor(ms / 60_000)} 分 ${Math.round((ms % 60_000) / 1000)} 秒` }
function elapsed(r: TimelineRow) { return r.ts ? fmt(Math.max(0, (now.value - r.ts) * 1000)) : '' }
const ICON: Record<string, string> = { completed: '✓', failed: '✕', waiting: '⏸', running: '' }
</script>

<template>
  <div v-if="rows.length" class="rounded border border-line text-xs">
    <button type="button" class="flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-raised/40" :aria-expanded="open" @click="open = !open">
      <span v-if="running && live" class="pulse inline-block h-2 w-2 rounded-full bg-evidence" aria-hidden="true" />
      <span v-else :class="failed ? 'text-danger' : waiting ? 'text-evidence' : 'text-ok'" aria-hidden="true">{{ failed ? '✕' : waiting ? '⏸' : '✓' }}</span>
      <span class="font-medium">{{ running && live ? '執行中' : failed ? '執行失敗' : waiting ? '等待你核准' : '已完成' }}</span>
      <span class="text-muted">{{ rows.length }} 個步驟<template v-if="!running || !live"> · 共 {{ fmt(totalMs) }}</template></span>
      <span class="ml-auto text-muted" aria-hidden="true">{{ open ? '▴' : '▾' }}</span>
    </button>
    <ol v-show="open" class="space-y-1 border-t border-line/70 px-3 py-2" :aria-live="live ? 'polite' : undefined">
      <li v-for="r in rows" :key="r.span_id" class="flex items-start gap-2">
        <span class="mt-0.5 grid h-3.5 w-3.5 shrink-0 place-items-center rounded-full text-[9px] leading-none"
              :class="r.status === 'running' ? 'border border-evidence' : r.status === 'failed' ? 'bg-danger/80 text-ink' : r.status === 'waiting' ? 'bg-evidence/70 text-ink' : 'bg-muted/70 text-ink'"
              aria-hidden="true">
          <span v-if="r.status === 'running'" class="pulse h-1.5 w-1.5 rounded-full bg-evidence" />
          <template v-else>{{ ICON[r.status] }}</template>
        </span>
        <span class="min-w-0 flex-1" :class="r.status === 'running' ? 'text-fg' : 'text-fg/75'">
          <span class="font-medium">{{ r.label }}</span><span class="text-muted">｜</span><span class="break-words">{{ r.detail }}</span>
        </span>
        <span class="num shrink-0 text-[11px]" :class="r.status === 'running' ? 'text-evidence' : 'text-muted'">
          {{ r.status === 'running' ? (live ? `進行中 ${elapsed(r)}` : '未完成') : r.status === 'waiting' ? '等待中' : fmt(r.duration_ms ?? 0) }}
        </span>
      </li>
    </ol>
  </div>
</template>

<style scoped>
.pulse { animation: pulse 1.2s ease-in-out infinite; }
@keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: .3; } }
@media (prefers-reduced-motion: reduce) { .pulse { animation: none; } }
</style>
