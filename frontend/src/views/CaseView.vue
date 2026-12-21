<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '@/services/api'
import { routeFor, useInvestigation } from '@/stores/investigation'
import { useWorkspace } from '@/stores/workspace'
import { CASE_TYPES, HYP_LABEL, STEP_LABEL, type CaseDetail, type Evidence, type Hypothesis, type Report, type RiskList } from '@/types/investigation'
import Notice from '@/components/common/Notice.vue'
import Term from '@/components/guide/Term.vue'
import CommentThread from '@/components/collab/CommentThread.vue'

const route = useRoute()
const router = useRouter()
const inv = useInvestigation()
const ws = useWorkspace()
const c = ref<CaseDetail | null>(null)
const risks = ref<RiskList | null>(null)
const evidence = ref<Evidence[]>([])
const reports = ref<Report[]>([])
const err = ref<string | null>(null)
const saved = ref(false)
const form = ref({ title: '', objective: '', case_type: 'explore', target_column: '', success_criteria: '', conclusion: '', limitations: '' })
const hyps = ref<Hypothesis[]>([])
const newHyp = ref('')
const id = computed(() => String(route.params.id))

async function load() {
  err.value = null
  try {
    const [cc, rr, ee, rp] = await Promise.all([
      api.get<CaseDetail>(`/cases/${id.value}`), api.get<RiskList>(`/cases/${id.value}/risks`),
      api.get<Evidence[]>(`/cases/${id.value}/evidence`), api.get<Report[]>('/reports', { case_id: id.value }),
    ])
    c.value = cc; risks.value = rr; evidence.value = ee; reports.value = rp
    form.value = { title: cc.title, objective: cc.objective, case_type: cc.case_type, target_column: cc.target_column ?? '',
      success_criteria: cc.success_criteria, conclusion: cc.conclusion, limitations: (cc.limitations ?? []).join('\n') }
    hyps.value = cc.hypotheses.map(h => ({ ...h }))
    if (inv.caseId !== cc.id) await inv.selectCase(cc.id)
  } catch (e) { err.value = (e as Error).message }
}
watch(id, load, { immediate: true })

async function save(patch?: Record<string, unknown>) {
  err.value = null; saved.value = false
  try {
    c.value = await api.patch<CaseDetail>(`/cases/${id.value}`, patch ?? {
      ...form.value, target_column: form.value.target_column || null,
      limitations: form.value.limitations.split('\n').map(s => s.trim()).filter(Boolean), hypotheses: hyps.value,
    })
    hyps.value = c.value.hypotheses.map(h => ({ ...h }))
    saved.value = true; setTimeout(() => { saved.value = false }, 2500)
    await inv.loadCases()
  } catch (e) { err.value = (e as Error).message }
}
function addHyp() { if (newHyp.value.trim()) { hyps.value.push({ id: '', text: newHyp.value.trim(), status: 'untested', evidence_ids: [], note: '' }); newHyp.value = '' } }

async function step(key: string, action: 'complete' | 'skip' | 'reset') {
  let note: string | null = null
  if (action === 'skip') {
    note = prompt('略過這一步的理由（必填步驟需要理由，會出現在案件紀錄中）：') ?? null
    if (note === null) return
  }
  try { await api.post(`/cases/${id.value}/steps/${key}/complete`, { action, note }); await load() } catch (e) { err.value = (e as Error).message }
}
async function scan() {
  try { risks.value = await api.post<RiskList>(`/cases/${id.value}/risk-scan`); await load() } catch (e) { err.value = (e as Error).message }
}
async function useDatasetVersion() { if (c.value?.dataset?.active_version_id) await save({ active_version_id: c.value.dataset.active_version_id }) }
async function openWorkspace(path = '/') {
  if (c.value?.dataset_id) { await ws.selectDataset(c.value.dataset_id); if (c.value.active_version_id) ws.versionId = c.value.active_version_id }
  router.push(path)
}
async function resetCase() {
  if (!confirm('把範例案件重設回初始狀態？證據、風險與報告會清除，資料切回原始版本（版本歷史與實驗仍保留在工作區）。')) return
  try { c.value = await api.post<CaseDetail>(`/cases/${id.value}/reset`); await load() } catch (e) { err.value = (e as Error).message }
}
async function newReport() {
  try { const r = await api.post<Report>('/reports', { case_id: id.value }); router.push({ path: '/reports', query: { report: r.id } }) } catch (e) { err.value = (e as Error).message }
}
const statusClass = (s: string) => ({ completed: 'text-ok', skipped: 'text-muted', needs_attention: 'text-danger', in_progress: 'text-evidence' } as Record<string, string>)[s] ?? 'text-fg/80'
const stepIcon = (s: string) => ({ completed: '✓', skipped: '–', needs_attention: '!', in_progress: '◐' } as Record<string, string>)[s] ?? '○'
async function goStep(r: string) {
  const to = routeFor(r, id.value)
  if (to.path.startsWith('/') && !['/risks', '/reports'].includes(to.path) && !to.path.startsWith('/cases')) await openWorkspace(to.path)
  else router.push(to)
}
</script>

<template>
  <div v-if="c" class="mx-auto max-w-6xl space-y-5">
    <Notice v-if="err" kind="error">{{ err }}</Notice>
    <section class="panel flex flex-wrap items-start gap-4 p-5">
      <div class="min-w-0 flex-1">
        <p class="text-xs text-muted">案件 · {{ CASE_TYPES.find(t => t.id === c!.case_type)?.label }} · {{ c.dataset?.name ?? '未連結資料' }}<span v-if="c.version"> · v{{ c.version.version_number }} {{ c.version.label }}（{{ c.version.row_count.toLocaleString() }} 列）</span></p>
        <h2 class="mt-1 !text-xl">{{ c.title }}</h2>
        <p class="mt-1 text-fg/85">{{ c.objective || '（尚未填寫調查問題）' }}</p>
      </div>
      <div class="flex flex-wrap gap-2">
        <button class="btn" :disabled="!c.dataset_id" @click="openWorkspace('/')">在專業工作區開啟</button>
        <button v-if="c.template_id" class="btn" @click="resetCase">重設範例</button>
      </div>
      <Notice v-if="c.version_drift" kind="warning" class="basis-full">
        案件使用 v{{ c.version?.version_number }}，但資料集目前使用中的是另一個版本（例如你在 Cleaning Studio 套用了新的清理）。
        <button class="ml-2 underline" @click="useDatasetVersion">改用資料集目前版本</button>
      </Notice>
    </section>

    <section v-if="c.next_action" class="panel border-evidence/40 p-5" data-tour="next-action">
      <p class="text-xs text-evidence">下一步</p>
      <div class="mt-1 flex flex-wrap items-center gap-3">
        <p class="min-w-0 flex-1"><span class="font-medium">{{ c.next_action.title }}</span>：{{ c.next_action.action }}<br /><span class="text-xs text-muted">為什麼：{{ c.next_action.why }}</span></p>
        <button class="btn btn-primary" @click="goStep(c.next_action.route)">前往</button>
      </div>
    </section>
    <Notice v-else kind="ok" data-tour="next-action">所有步驟都已完成或略過。記得確認報告中的限制與未處理風險。</Notice>

    <div class="grid gap-5 lg:grid-cols-[1fr_22rem]">
      <section class="panel p-5" data-tour="case-steps">
        <div class="flex items-baseline gap-3"><h2 class="mr-auto">調查步驟</h2>
          <span class="num text-sm text-muted">{{ c.summary.steps_done }}/{{ c.summary.steps_total }}</span></div>
        <p class="mt-1 text-xs text-muted">{{ c.summary.note }}</p>
        <ol class="mt-3 space-y-2">
          <li v-for="(s, i) in c.steps" :key="s.key" class="flex flex-wrap items-start gap-3 rounded border border-line/60 p-3">
            <span class="w-5 text-center" :class="statusClass(s.status)" :aria-label="STEP_LABEL[s.status]">{{ stepIcon(s.status) }}</span>
            <div class="min-w-0 flex-1">
              <p><span class="text-muted">{{ i + 1 }}.</span> {{ s.title }}<span v-if="s.optional" class="chip ml-1">選填</span>
                <span class="ml-2 text-xs" :class="statusClass(s.status)">{{ STEP_LABEL[s.status] }}{{ s.manual ? '（手動）' : '' }}</span></p>
              <p class="text-xs text-muted">完成條件：{{ s.done_when }}<span v-if="s.note"> · 備註：{{ s.note }}</span></p>
            </div>
            <div class="flex gap-1">
              <button class="btn !px-2 !py-0.5 text-xs" @click="goStep(s.route)">前往</button>
              <button v-if="!s.manual && s.status !== 'completed'" class="btn !px-2 !py-0.5 text-xs" title="手動標記為完成" @click="step(s.key, 'complete')">完成</button>
              <button v-if="!s.manual && s.status !== 'skipped'" class="btn !px-2 !py-0.5 text-xs" @click="step(s.key, 'skip')">略過</button>
              <button v-if="s.manual" class="btn !px-2 !py-0.5 text-xs" title="改回自動判斷" @click="step(s.key, 'reset')">還原</button>
            </div>
          </li>
        </ol>
      </section>

      <div class="space-y-5">
        <section class="panel p-5">
          <div class="flex items-baseline gap-2"><h2 class="mr-auto">風險</h2><button class="btn !py-0.5 text-xs" :disabled="!c.dataset_id" @click="scan">重新掃描</button></div>
          <p class="mt-1 text-xs text-muted">{{ c.last_scan_at ? `上次掃描 ${new Date(c.last_scan_at).toLocaleString('zh-TW', { hour12: false })}` : '尚未掃描' }}</p>
          <ul v-if="risks" class="mt-2 space-y-1 text-sm">
            <li v-for="(d, k) in risks.summary.by_dimension" :key="k" class="flex justify-between"><span>{{ d.label }}</span><span class="num" :class="d.open ? 'text-evidence' : 'text-muted'">{{ d.open }}</span></li>
          </ul>
          <RouterLink to="/risks" class="mt-3 inline-block text-sm text-data hover:underline">開啟風險中心 →</RouterLink>
        </section>
        <section class="panel p-5">
          <div class="flex items-baseline"><h2 class="mr-auto">證據</h2><span class="num text-sm text-muted">{{ evidence.length }}</span></div>
          <ul class="mt-2 space-y-1 text-sm"><li v-for="e in evidence.slice(-5).reverse()" :key="e.id" class="truncate">• {{ e.title }}</li></ul>
          <RouterLink to="/evidence" class="mt-3 inline-block text-sm text-data hover:underline">開啟證據板 →</RouterLink>
        </section>
        <section class="panel p-5">
          <div class="flex items-baseline"><h2 class="mr-auto">報告</h2><button class="btn !py-0.5 text-xs" @click="newReport">新報告</button></div>
          <ul class="mt-2 space-y-1 text-sm"><li v-for="r in reports" :key="r.id"><RouterLink :to="{ path: '/reports', query: { report: r.id } }" class="hover:underline">{{ r.title }}</RouterLink> <span class="text-xs text-muted">{{ r.status === 'locked' ? '已發布鎖定' : r.status === 'rendered' ? '已產生' : '草稿' }}</span></li></ul>
        </section>
        <section v-if="c.settings?.learning_goals?.length" class="panel p-5">
          <h2>學習重點</h2>
          <ul class="mt-2 list-disc pl-5 text-sm text-fg/85"><li v-for="g in c.settings.learning_goals" :key="g">{{ g }}</li></ul>
        </section>
      </div>
    </div>

    <section class="panel p-5" data-tour="hypotheses">
      <h2><Term k="hypothesis">假設</Term></h2>
      <p class="mt-1 text-xs text-muted">每個假設都要有統計證據才能標為「獲得支持」或「被反駁」；未檢驗的假設會顯示在案件進度中。</p>
      <ul class="mt-3 space-y-2">
        <li v-for="(h, i) in hyps" :key="h.id || i" class="flex flex-wrap items-center gap-2">
          <input v-model="h.text" class="field min-w-0 flex-1" maxlength="500" :aria-label="`假設 ${i + 1}`" />
          <select v-model="h.status" class="field w-28" :aria-label="`假設 ${i + 1} 狀態`"><option v-for="(l, k) in HYP_LABEL" :key="k" :value="k">{{ l }}</option></select>
          <span class="text-xs text-muted">證據 {{ h.evidence_ids.length }}</span>
          <button class="text-xs text-muted hover:text-danger" @click="hyps.splice(i, 1)">刪除</button>
        </li>
      </ul>
      <div class="mt-2 flex gap-2"><input v-model="newHyp" class="field flex-1" placeholder="新增假設，例如：有電梯的物件租金比較高" @keydown.enter.prevent="addHyp" /><button class="btn" @click="addHyp">新增</button></div>
    </section>

    <section class="panel p-5">
      <h2>問題、結論與限制</h2>
      <form class="mt-3 grid gap-3 md:grid-cols-2" @submit.prevent="save()">
        <div><label class="label" for="cv-title">案件名稱</label><input id="cv-title" v-model="form.title" class="field w-full" maxlength="200" /></div>
        <div class="flex gap-2">
          <div class="flex-1"><label class="label" for="cv-type">類型</label><select id="cv-type" v-model="form.case_type" class="field w-full"><option v-for="t in CASE_TYPES" :key="t.id" :value="t.id">{{ t.label }}</option></select></div>
          <div class="flex-1"><label class="label" for="cv-tgt">目標欄位</label><select id="cv-tgt" v-model="form.target_column" class="field w-full"><option value="">（無）</option><option v-for="col in c.version?.columns ?? []" :key="col">{{ col }}</option></select></div>
        </div>
        <div class="md:col-span-2"><label class="label" for="cv-obj">調查問題</label><textarea id="cv-obj" v-model="form.objective" rows="2" class="field w-full" /></div>
        <div class="md:col-span-2"><label class="label" for="cv-sc">成功條件</label><textarea id="cv-sc" v-model="form.success_criteria" rows="2" class="field w-full" /></div>
        <div class="md:col-span-2"><label class="label" for="cv-con">結論（會放在報告摘要；請避免「導致」「造成」等因果用語）</label><textarea id="cv-con" v-model="form.conclusion" rows="4" class="field w-full" /></div>
        <div class="md:col-span-2"><label class="label" for="cv-lim">限制（一行一項）</label><textarea id="cv-lim" v-model="form.limitations" rows="3" class="field w-full" /></div>
        <div class="flex items-center gap-3 md:col-span-2"><button class="btn btn-primary">儲存</button><span v-if="saved" class="text-sm text-ok" role="status">已儲存</span></div>
      </form>
    </section>

    <section class="panel p-5"><h2>討論</h2><CommentThread class="mt-2" resource-type="case" :resource-id="c.id" /></section>
  </div>
  <p v-else-if="err" class="text-danger">{{ err }}</p>
  <p v-else class="text-muted">載入中…</p>
</template>
