<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAgentDock } from '@/stores/agentDock'
import AgentChat from '@/components/agent/AgentChat.vue'
import AgentSprite from '@/components/agent/AgentSprite.vue'

/**
 * Mounted once in App.vue, outside <RouterView>, so the agent follows you to every page and a
 * running answer keeps streaming while you navigate. The panel opens on whichever side of the
 * sprite has more room, so it never covers the sprite you click to close it.
 */
const SPRITE = 64
const GAP = 10
const PAD = 12
const dock = useAgentDock()
const route = useRoute()
const router = useRouter()
const vw = ref(window.innerWidth)
const vh = ref(window.innerHeight)
const onResize = () => { vw.value = window.innerWidth; vh.value = window.innerHeight }
onMounted(() => window.addEventListener('resize', onResize))
onBeforeUnmount(() => window.removeEventListener('resize', onResize))

const panel = computed(() => {
  const w = Math.min(420, vw.value - 2 * PAD)
  const spriteLeft = vw.value - dock.right - SPRITE
  const spriteTop = vh.value - dock.bottom - SPRITE
  const roomAbove = spriteTop - GAP - PAD
  const roomBelow = vh.value - (spriteTop + SPRITE) - GAP - PAD
  const above = roomAbove >= roomBelow
  const h = Math.max(260, Math.min(620, above ? roomAbove : roomBelow))
  // horizontally: line the panel up with the sprite, extending toward the middle of the screen
  const toLeft = spriteLeft + SPRITE / 2 > vw.value / 2
  let left = toLeft ? spriteLeft + SPRITE - w : spriteLeft
  left = Math.min(Math.max(left, PAD), vw.value - w - PAD)
  let top = above ? spriteTop - GAP - h : spriteTop + SPRITE + GAP
  top = Math.min(Math.max(top, PAD), vh.value - h - PAD)
  return { style: { left: `${left}px`, top: `${top}px`, width: `${w}px`, height: `${h}px` },
           origin: `${toLeft ? 'right' : 'left'} ${above ? 'bottom' : 'top'}` }
})

// old links to the retired /agent page land here with ?agent=open
watch(() => route.query.agent, v => {
  if (v === 'open') { dock.toggle(true); void router.replace({ query: { ...route.query, agent: undefined } }) }
}, { immediate: true })

function onKey(e: KeyboardEvent) { if (e.key === 'Escape' && dock.open) dock.toggle(false) }
</script>

<template>
  <Transition name="pop">
    <section
      v-show="dock.open" id="agent-panel"
      class="panel fixed z-[59] flex flex-col overflow-hidden shadow-2xl shadow-black/50"
      :style="{ ...panel.style, transformOrigin: panel.origin }"
      role="dialog" aria-label="AI 偵探助手" @keydown="onKey"
    >
      <AgentChat />
    </section>
  </Transition>
  <AgentSprite data-tour="agent-sprite" />
</template>

<style scoped>
.pop-enter-active, .pop-leave-active { transition: opacity .16s ease, transform .16s ease; }
.pop-enter-from, .pop-leave-to { opacity: 0; transform: scale(.92); }
@media (prefers-reduced-motion: reduce) { .pop-enter-active, .pop-leave-active { transition: none; } }
</style>
