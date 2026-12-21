<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { useAgentDock } from '@/stores/agentDock'
import type { CodeDraft } from '@/composables/useAgentRun'

/** Code the SQL / Python engineer wrote: put it into the editor (not run) or copy it. */
const props = defineProps<{ draft: CodeDraft }>()
const dock = useAgentDock()
const router = useRouter()
const copied = ref(false)
function toEditor() {
  dock.sendToEditor(props.draft.language, props.draft.code)
  router.push(props.draft.language === 'sql' ? '/sql' : '/python')
}
async function copy() {
  try { await navigator.clipboard.writeText(props.draft.code); copied.value = true; setTimeout(() => (copied.value = false), 1500) } catch { /* ignore */ }
}
</script>

<template>
  <div class="mt-2 flex flex-wrap items-center gap-2 text-xs">
    <span class="chip">{{ draft.language === 'sql' ? 'SQL' : 'Python' }}{{ draft.run ? '・已執行' : '・未執行' }}</span>
    <button class="btn !py-0.5 text-xs" @click="toEditor">放進 {{ draft.language === 'sql' ? 'SQL Editor' : 'Python Editor' }}</button>
    <button class="btn !py-0.5 text-xs" @click="copy">{{ copied ? '已複製' : '複製' }}</button>
  </div>
</template>
