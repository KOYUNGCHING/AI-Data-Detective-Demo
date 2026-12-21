<script setup lang="ts">
import { computed } from 'vue'
import { AGENTS, type AgentCode } from '@/agents/roster'

const props = defineProps<{ agent?: string | null; live?: boolean }>()
const meta = computed(() => (props.agent && props.agent in AGENTS ? AGENTS[props.agent as AgentCode] : null))
</script>

<template>
  <span v-if="meta" class="inline-flex items-center gap-1 rounded-full border border-line px-2 py-0.5 text-[11px] text-muted" :title="meta.role">
    <span aria-hidden="true">{{ meta.icon }}</span><span class="text-fg/90">{{ meta.name }}</span><span v-if="live" class="text-evidence">回答中…</span>
  </span>
</template>
