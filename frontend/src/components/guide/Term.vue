<script setup lang="ts">
// A professional term with a plain-language explanation on hover / focus (spec §23).
import { computed } from 'vue'
import { GLOSSARY } from '@/help/content'

const props = defineProps<{ k: string }>()
const g = computed(() => GLOSSARY[props.k])
</script>

<template>
  <span v-if="g" tabindex="0" class="cursor-help border-b border-dotted border-muted" :title="`${g.term}：${g.plain}${g.caution ? `（注意：${g.caution}）` : ''}`"><slot>{{ g.term }}</slot></span>
  <span v-else><slot /></span>
</template>
