<script setup lang="ts">
// "＋ 證據" button for any result card (spec §22.3). Shows source, version and an editable title before adding.
import { computed, ref } from 'vue'
import { useInvestigation } from '@/stores/investigation'
import { STANCE_LABEL, type Stance } from '@/types/investigation'

const props = defineProps<{ sourceType: string; sourceId: string | null | undefined; defaultTitle?: string; versionLabel?: string; label?: string }>()
const inv = useInvestigation()
const open = ref(false)
const caseId = ref<string>('')
const title = ref('')
const claim = ref('')
const stance = ref<Stance>('contextual')
const hypothesisId = ref('')
const busy = ref(false)
const err = ref<string | null>(null)

const hyps = computed(() => inv.cases.find(c => c.id === caseId.value)?.hypotheses ?? [])
const activeCases = computed(() => inv.cases.filter(c => c.status !== 'archived'))

async function toggle() {
  open.value = !open.value
  err.value = null
  if (open.value) {
    if (!inv.cases.length) await inv.loadCases()
    caseId.value = inv.caseId ?? activeCases.value[0]?.id ?? ''
    title.value = props.defaultTitle ?? ''
  }
}

async function add() {
  if (!caseId.value || !props.sourceId) return
  busy.value = true; err.value = null
  try {
    await inv.addEvidence(caseId.value, {
      source_type: props.sourceType, source_id: props.sourceId, title: title.value || null, claim: claim.value,
      stance: stance.value, hypothesis_id: hypothesisId.value || null,
    })
    open.value = false; claim.value = ''; hypothesisId.value = ''; stance.value = 'contextual'
  } catch (e) { err.value = (e as Error).message } finally { busy.value = false }
}
</script>

<template>
  <div class="relative inline-block">
    <button type="button" class="btn !px-2 !py-0.5 text-xs" :disabled="!sourceId" :aria-expanded="open" @click="toggle"
            title="把這個結果加入案件的證據板">＋ {{ label ?? '證據' }}</button>
    <div v-if="open" class="panel absolute right-0 top-full z-40 mt-1 w-80 space-y-2 p-3 text-left shadow-xl" role="dialog" aria-label="加入證據" data-tour="add-evidence-dialog">
      <p class="text-xs text-muted">來源：<span class="font-mono">{{ sourceType }} {{ sourceId }}</span><span v-if="versionLabel"> · {{ versionLabel }}</span></p>
      <template v-if="activeCases.length">
        <div><label class="label" for="atc-case">案件</label>
          <select id="atc-case" v-model="caseId" class="field w-full"><option v-for="c in activeCases" :key="c.id" :value="c.id">{{ c.title }}</option></select></div>
        <div><label class="label" for="atc-title">標題（可留白自動產生）</label><input id="atc-title" v-model="title" class="field w-full" maxlength="300" /></div>
        <div><label class="label" for="atc-claim">這個結果支持或反駁什麼主張？</label><textarea id="atc-claim" v-model="claim" rows="2" class="field w-full" maxlength="2000" /></div>
        <div class="flex gap-2">
          <div class="flex-1"><label class="label" for="atc-stance">立場</label>
            <select id="atc-stance" v-model="stance" class="field w-full"><option v-for="(l, k) in STANCE_LABEL" :key="k" :value="k">{{ l }}</option></select></div>
          <div v-if="hyps.length" class="flex-1"><label class="label" for="atc-h">對應假設</label>
            <select id="atc-h" v-model="hypothesisId" class="field w-full"><option value="">（無）</option><option v-for="h in hyps" :key="h.id" :value="h.id">{{ h.text }}</option></select></div>
        </div>
        <p v-if="err" class="text-xs text-danger" role="alert">{{ err }}</p>
        <div class="flex justify-end gap-2"><button class="btn" type="button" @click="open = false">取消</button>
          <button class="btn btn-primary" type="button" :disabled="busy || !caseId" @click="add">加入證據板</button></div>
      </template>
      <p v-else class="text-sm">還沒有案件。<RouterLink to="/cases" class="text-data underline" @click="open = false">建立一個案件</RouterLink>後就能收集證據。</p>
    </div>
  </div>
</template>
