<script setup lang="ts">
defineProps<{ kind?: 'error' | 'warning' | 'info' | 'ok'; title?: string }>()
</script>

<template>
  <div class="rounded border px-3 py-2 text-sm"
       :role="kind === 'error' ? 'alert' : 'status'"
       :class="{
         'border-danger/50 bg-danger/10 text-danger': kind === 'error',
         'border-evidence/50 bg-evidence-soft text-evidence': kind === 'warning',
         'border-ok/40 bg-ok/10 text-ok': kind === 'ok',
         'border-line bg-raised/50 text-fg/85': !kind || kind === 'info',
       }">
    <p v-if="title" class="font-medium">{{ title }}</p>
    <div :class="title ? 'text-fg/80' : ''"><slot /></div>
  </div>
</template>
