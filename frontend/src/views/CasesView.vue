<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '@/services/api'
import { useInvestigation } from '@/stores/investigation'
import { useWorkspace } from '@/stores/workspace'
import { CASE_TYPES, type CaseDetail, type CaseTemplate } from '@/types/investigation'
import Notice from '@/components/common/Notice.vue'

const inv = useInvestigation()
const ws = useWorkspace()
const router = useRouter()
const templates = ref<CaseTemplate[]>([])
const err = ref<string | null>(null)
const busy = ref<string | null>(null)
const form = ref({ title: '', objective: '', case_type: 'explore', dataset_id: '', target_column: '', hypotheses: '', success_criteria: '' })
const showArchived = ref(false)

onMounted(async () => {
  templates.value = await api.get<CaseTemplate[]>('/case-templates')
  await inv.loadCases()
  form.value.dataset_id = ws.datasetId ?? ''
})
const columns = computed(() => ws.datasets.find(d => d.id === form.value.dataset_id)?.active_version?.schema?.map(c => c.name) ?? [])

async function open(c: CaseDetail) {
  await inv.selectCase(c.id)
  if (c.dataset_id) { await ws.loadDatasets(); await ws.selectDataset(c.dataset_id); if (c.active_version_id) ws.versionId = c.active_version_id }
  router.push(`/cases/${c.id}`)
}

async function fromTemplate(t: CaseTemplate) {
  busy.value = t.id; err.value = null
  try { await open(await api.post<CaseDetail>(`/cases/from-template/${t.id}`)) } catch (e) { err.value = (e as Error).message } finally { busy.value = null }
}

async function create() {
  busy.value = 'new'; err.value = null
  try {
    const c = await api.post<CaseDetail>('/cases', {
      ...form.value, dataset_id: form.value.dataset_id || null, target_column: form.value.target_column || null,
      hypotheses: form.value.hypotheses.split('\n').map(s => s.trim()).filter(Boolean),
    })
    await open(c)
  } catch (e) { err.value = (e as Error).message } finally { busy.value = null }
}
const list = computed(() => inv.cases.filter(c => showArchived.value || c.status !== 'archived'))
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-5">
    <Notice v-if="err" kind="error">{{ err }}</Notice>
    <section class="panel p-5">
      <h2>範例案件</h2>
      <p class="mt-1 text-sm text-muted">一鍵建立獨立的資料副本與案件。範例只給調查問題與學習重點，答案要自己找。</p>
      <div class="mt-4 grid gap-4 md:grid-cols-3">
        <article v-for="t in templates" :key="t.id" class="flex flex-col rounded border border-line p-4">
          <h3>{{ t.title }}</h3>
          <p class="mt-1 text-sm text-fg/85">{{ t.objective }}</p>
          <ul class="mt-2 list-disc pl-5 text-xs text-muted"><li v-for="g in t.learning_goals" :key="g">{{ g }}</li></ul>
          <button class="btn btn-primary mt-auto self-start" :data-tour="`template-${t.id}`" :disabled="!t.available || busy !== null" @click="fromTemplate(t)">{{ busy === t.id ? '建立中…' : '開始調查' }}</button>
        </article>
      </div>
    </section>

    <div class="grid gap-5 lg:grid-cols-[1fr_24rem]">
      <section class="panel p-5">
        <div class="flex items-baseline gap-3"><h2 class="mr-auto">我的案件</h2>
          <label class="text-xs text-muted"><input v-model="showArchived" type="checkbox" class="mr-1" />顯示封存</label></div>
        <p v-if="!list.length" class="mt-3 text-muted">還沒有案件。從範例開始，或在右邊建立自己的案件。也可以不建立案件，直接使用左側的專業工作區。</p>
        <ul class="mt-3 divide-y divide-line/60">
          <li v-for="c in list" :key="c.id" class="flex flex-wrap items-center gap-3 py-3">
            <button class="min-w-0 flex-1 text-left" @click="open(c as CaseDetail)">
              <p class="font-medium hover:underline">{{ c.title }} <span v-if="c.id === inv.caseId" class="chip ml-1">目前案件</span><span v-if="c.status !== 'active'" class="chip ml-1">{{ c.status }}</span></p>
              <p class="truncate text-xs text-muted">{{ c.objective || '（尚未填寫調查問題）' }} · {{ c.dataset_name ?? '未連結資料' }}</p>
            </button>
            <span class="num text-xs text-muted" :title="c.progress?.note">步驟 {{ c.progress?.steps_done }}/{{ c.progress?.steps_total }}</span>
            <span class="text-xs" :class="(c.open_risks?.error ?? 0) + (c.open_risks?.blocked ?? 0) ? 'text-danger' : 'text-muted'">✕ {{ (c.open_risks?.error ?? 0) + (c.open_risks?.blocked ?? 0) }} ⚠ {{ c.open_risks?.warning ?? 0 }}</span>
            <span class="text-xs text-muted">證據 {{ c.evidence_count ?? 0 }}</span>
          </li>
        </ul>
      </section>

      <section class="panel p-5">
        <h2>建立案件</h2>
        <form class="mt-3 space-y-3" @submit.prevent="create">
          <div><label class="label" for="c-title">案件名稱</label><input id="c-title" v-model="form.title" required maxlength="200" class="field w-full" /></div>
          <div><label class="label" for="c-obj">調查問題</label><textarea id="c-obj" v-model="form.objective" rows="2" class="field w-full" placeholder="例如：哪些因素和租金有關？" /></div>
          <div class="flex gap-2">
            <div class="flex-1"><label class="label" for="c-type">類型</label><select id="c-type" v-model="form.case_type" class="field w-full"><option v-for="t in CASE_TYPES" :key="t.id" :value="t.id">{{ t.label }}</option></select></div>
            <div class="flex-1"><label class="label" for="c-ds">資料集</label><select id="c-ds" v-model="form.dataset_id" class="field w-full"><option value="">（稍後再選）</option><option v-for="d in ws.datasets" :key="d.id" :value="d.id">{{ d.name }}</option></select></div>
          </div>
          <div v-if="columns.length"><label class="label" for="c-tgt">目標欄位（選填）</label><select id="c-tgt" v-model="form.target_column" class="field w-full"><option value="">（無）</option><option v-for="c in columns" :key="c">{{ c }}</option></select></div>
          <div><label class="label" for="c-h">假設（一行一個，選填）</label><textarea id="c-h" v-model="form.hypotheses" rows="3" class="field w-full" /></div>
          <div><label class="label" for="c-s">成功條件（選填）</label><textarea id="c-s" v-model="form.success_criteria" rows="2" class="field w-full" /></div>
          <button class="btn btn-primary w-full justify-center" :disabled="busy !== null || !form.title">建立並開啟</button>
        </form>
      </section>
    </div>
  </div>
</template>
