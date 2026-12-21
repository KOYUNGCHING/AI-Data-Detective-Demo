<script setup lang="ts">
// Guided mode: page purpose, when to use it, common mistakes, terms, and the case's next action.
// Professional mode: the same content behind a small "?" toggle.
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { GLOSSARY, PAGE_HELP } from '@/help/content'
import { routeFor, useInvestigation } from '@/stores/investigation'

const props = defineProps<{ page: string }>()
const inv = useInvestigation()
const route = useRoute()
const manualOpen = ref(false)
const help = computed(() => PAGE_HELP[props.page])
const show = computed(() => (inv.guided && !hidden.value) || manualOpen.value)
const hidden = ref(false)
const next = computed(() => inv.current?.next_action ?? null)
const nextLink = computed(() => next.value ? routeFor(next.value.route, inv.current?.id) : null)
const onNextPage = computed(() => nextLink.value?.path === route.path)
</script>

<template>
  <div v-if="help" class="mb-4">
    <div v-if="show" class="panel border-evidence/30 p-4 text-sm" role="note" aria-label="本頁說明">
      <div class="flex items-start gap-3">
        <div class="min-w-0 flex-1 space-y-1.5">
          <p><span class="font-medium text-evidence">本頁目的</span>　{{ help.purpose }}</p>
          <p><span class="font-medium text-evidence">何時使用</span>　{{ help.when }}</p>
          <div v-if="help.pitfalls.length"><span class="font-medium text-evidence">常見錯誤</span>
            <ul class="ml-5 list-disc text-fg/85"><li v-for="p in help.pitfalls" :key="p">{{ p }}</li></ul></div>
          <p v-if="help.terms?.length" class="flex flex-wrap gap-1.5 pt-1">
            <span v-for="t in help.terms" :key="t" class="chip" :title="GLOSSARY[t]?.plain">{{ GLOSSARY[t]?.term ?? t }}</span>
          </p>
        </div>
        <button class="text-xs text-muted hover:text-fg" @click="manualOpen = false; hidden = true">收起</button>
      </div>
      <div v-if="inv.guided && next && inv.current" class="mt-3 flex flex-wrap items-center gap-3 border-t border-line pt-3">
        <span class="text-xs text-muted">案件「{{ inv.current.title }}」的下一步</span>
        <span class="font-medium">{{ next.title }}：</span><span class="text-fg/85">{{ next.action }}</span>
        <RouterLink v-if="nextLink && !onNextPage" :to="nextLink" class="btn btn-primary ml-auto !py-0.5 text-xs">前往</RouterLink>
        <span v-else class="ml-auto text-xs text-ok">就是這一頁</span>
      </div>
    </div>
    <button v-else class="text-xs text-muted hover:text-fg" :aria-expanded="false" @click="manualOpen = true; hidden = false">? 本頁說明</button>
  </div>
</template>
