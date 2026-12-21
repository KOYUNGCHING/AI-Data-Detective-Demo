<script setup lang="ts">
import { ref } from 'vue'
import type { Citation } from '@/composables/useAgentRun'

/** Sources of a guide / coach answer: click a title to read the passage, or jump to the page it describes. */
defineProps<{ citations: Citation[] }>()
const open = ref<string | null>(null)
</script>

<template>
  <div v-if="citations.length" class="mt-2 text-xs">
    <p class="text-muted">出處</p>
    <ul class="mt-1 space-y-1">
      <li v-for="(c, i) in citations" :key="c.chunk_id" class="rounded border border-line/70">
        <button class="flex w-full items-center gap-2 px-2 py-1 text-left hover:bg-raised" :aria-expanded="open === c.chunk_id" @click="open = open === c.chunk_id ? null : c.chunk_id">
          <span class="num text-muted">[{{ i + 1 }}]</span><span class="min-w-0 flex-1 truncate">{{ c.title }}｜{{ c.section }}</span><span class="text-muted">{{ open === c.chunk_id ? '收起' : '看原文' }}</span>
        </button>
        <div v-if="open === c.chunk_id" class="border-t border-line/60 px-2 py-1.5">
          <p v-if="c.text" class="whitespace-pre-wrap text-fg/85">{{ c.text }}</p>
          <p class="mt-1 text-muted">平台文件：<code>{{ c.doc }}</code><RouterLink v-if="c.page" :to="c.page" class="ml-2 text-data hover:underline">前往這一頁</RouterLink></p>
        </div>
      </li>
    </ul>
  </div>
</template>
