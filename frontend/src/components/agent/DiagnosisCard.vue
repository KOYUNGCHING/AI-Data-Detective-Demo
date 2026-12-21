<script setup lang="ts">
import { useRouter } from 'vue-router'
import { useAgentDock } from '@/stores/agentDock'

/** The ML coach's findings with one-click actions; every action that changes something is approved in the chat first. */
interface Action { tool: string; title: string; args: Record<string, unknown> }
interface Finding { code: string; severity: 'error' | 'warning' | 'info'; title: string; evidence?: Record<string, unknown>; advice: string[]; actions: Action[] }
defineProps<{ experimentId: string; findings: Finding[] }>()
const dock = useAgentDock()
const router = useRouter()
const DOT = { error: 'bg-danger', warning: 'bg-evidence', info: 'bg-data' }
function act(a: Action) {
  if (a.tool === 'open_page') { router.push(String(a.args.page ?? '/')); return }
  dock.ask(`執行建議：${a.title}`, { agent: 'analyst', action: { tool: a.tool, args: a.args, title: a.title } })
}
</script>

<template>
  <div class="mt-2 rounded border border-line/70 p-2.5 text-xs">
    <p class="text-muted">模型診斷（依重要性）</p>
    <p v-if="!findings.length" class="mt-1">沒有發現明顯的問題。</p>
    <ol class="mt-1 space-y-2">
      <li v-for="f in findings" :key="f.code" class="flex gap-2">
        <span class="mt-1.5 h-2 w-2 shrink-0 rounded-full" :class="DOT[f.severity]" :title="f.severity" aria-hidden="true" />
        <div class="min-w-0 flex-1">
          <p class="text-fg">{{ f.title }} <code class="text-[10.5px] text-muted">{{ f.code }}</code></p>
          <p class="text-muted">{{ f.advice[0] }}</p>
          <div v-if="f.actions.length" class="mt-1 flex flex-wrap gap-1.5">
            <button v-for="a in f.actions" :key="a.title" class="btn !py-0.5 text-xs" @click="act(a)">{{ a.tool === 'open_page' ? '前往' : '執行' }}：{{ a.title }}</button>
          </div>
        </div>
      </li>
    </ol>
    <p class="mt-2 text-[11px] text-muted">「執行」會在對話中先請你核准，核准前不會改任何東西。</p>
  </div>
</template>
