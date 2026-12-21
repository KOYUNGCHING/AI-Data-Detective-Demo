<script setup lang="ts">
// Minimal, safe markdown for model output: everything is HTML-escaped first, then a small subset is formatted.
import { computed } from 'vue'

const props = defineProps<{ text: string }>()

function esc(s: string) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
}
function inline(s: string) {
  return esc(s)
    .replace(/`([^`]+)`/g, '<code class="rounded bg-ink px-1 font-mono text-[12.5px]">$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
}

const html = computed(() => {
  const out: string[] = []
  let list: 'ul' | 'ol' | null = null
  const close = () => { if (list) { out.push(`</${list}>`); list = null } }
  for (const raw of props.text.split('\n')) {
    const line = raw.trimEnd()
    const ul = line.match(/^\s*[-*•]\s+(.*)$/)
    const ol = line.match(/^\s*\d+[.)]\s+(.*)$/)
    const h = line.match(/^#{1,4}\s+(.*)$/)
    if (ul || ol) {
      const kind = ul ? 'ul' : 'ol'
      if (list !== kind) { close(); out.push(kind === 'ul' ? '<ul class="my-1.5 list-disc space-y-0.5 pl-5">' : '<ol class="my-1.5 list-decimal space-y-0.5 pl-5">'); list = kind }
      out.push(`<li>${inline((ul ?? ol)![1])}</li>`)
    } else {
      close()
      if (h) out.push(`<p class="mt-3 font-semibold">${inline(h[1])}</p>`)
      else if (line.trim()) out.push(`<p class="my-1.5">${inline(line)}</p>`)
    }
  }
  close()
  return out.join('')
})
</script>

<template>
  <!-- eslint-disable-next-line vue/no-v-html -- content is escaped above -->
  <div class="leading-relaxed" v-html="html" />
</template>
