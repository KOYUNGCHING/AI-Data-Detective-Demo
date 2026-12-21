<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api } from '@/services/api'
import { routeFor, useInvestigation } from '@/stores/investigation'
import { STANCE_LABEL, type Evidence, type Stance } from '@/types/investigation'
import EvidenceSnapshot from '@/components/case/EvidenceSnapshot.vue'
import Notice from '@/components/common/Notice.vue'
import CommentThread from '@/components/collab/CommentThread.vue'

const inv = useInvestigation()
const items = ref<Evidence[]>([])
const editing = ref<string | null>(null)
const draft = ref({ title: '', claim: '', stance: 'contextual' as Stance, interpretation: '', limitations: '', hypothesis_id: '' })
const err = ref<string | null>(null)
const filter = ref<'all' | Stance>('all')
interface EvidenceRevision { revision: number; source_type: string; source_id: string; dataset_version_id: string | null; change_summary: { changed_count?: number; changes?: { path: string; old: unknown; new: unknown }[] }; created_at: string }
const refreshing = ref<string | null>(null)
const histories = ref<Record<string, EvidenceRevision[]>>({})
const comparisons = ref<Record<string, { changed_count: number; changes: { path: string; old: unknown; new: unknown }[] }>>({})

async function load() {
  if (!inv.caseId) { items.value = []; return }
  try { items.value = await api.get<Evidence[]>(`/cases/${inv.caseId}/evidence`) } catch (e) { err.value = (e as Error).message }
}
watch(() => inv.caseId, load, { immediate: true })

function edit(e: Evidence) {
  editing.value = e.id
  draft.value = { title: e.title, claim: e.claim, stance: e.stance, interpretation: e.interpretation, limitations: e.limitations.join('\n'), hypothesis_id: e.hypothesis_id ?? '' }
}
async function save(e: Evidence) {
  try {
    await api.patch(`/evidence/${e.id}`, { ...draft.value, hypothesis_id: draft.value.hypothesis_id || null,
      limitations: draft.value.limitations.split('\n').map(s => s.trim()).filter(Boolean) })
    editing.value = null; await load(); await inv.loadCurrent()
  } catch (x) { err.value = (x as Error).message }
}
async function remove(e: Evidence) {
  if (!confirm(`從證據板移除「${e.title}」？原始結果不會被刪除。`)) return
  try { await api.del(`/evidence/${e.id}`); await load(); await inv.loadCurrent() } catch (x) { err.value = (x as Error).message }
}
async function move(e: Evidence, dir: -1 | 1) {
  const i = items.value.findIndex(x => x.id === e.id)
  const other = items.value[i + dir]
  if (!other) return
  await api.patch(`/evidence/${e.id}`, { position: other.position })
  await api.patch(`/evidence/${other.id}`, { position: e.position })
  await load()
}
async function refresh(e: Evidence, rerun = true) {
  refreshing.value = e.id; err.value = null
  try {
    const result = await api.post<{ evidence: Evidence; comparison: { changed_count: number; changes: { path: string; old: unknown; new: unknown }[] } }>(`/evidence/${e.id}/refresh`, { rerun })
    comparisons.value[e.id] = result.comparison
    await load(); histories.value[e.id] = await api.get(`/evidence/${e.id}/history`)
  } catch (x) { err.value = (x as Error).message } finally { refreshing.value = null }
}
async function toggleHistory(e: Evidence) {
  if (histories.value[e.id]) { delete histories.value[e.id]; return }
  try { histories.value[e.id] = await api.get(`/evidence/${e.id}/history`) } catch (x) { err.value = (x as Error).message }
}
const shown = computed(() => items.value.filter(e => filter.value === 'all' || e.stance === filter.value))
const hyps = computed(() => inv.current?.hypotheses ?? [])
const sourceLabel: Record<string, string> = { chart: '圖表', analysis_run: '分析', query: 'SQL', python_run: 'Python', experiment: '實驗', feature_set: '特徵集', risk_finding: '風險', agent_run: 'Agent', profile: '資料概況' }
const rerunnable = new Set(['chart', 'analysis_run', 'query', 'python_run', 'experiment', 'feature_set', 'profile'])
const stanceClass = (s: Stance) => ({ supports: 'border-ok/60 text-ok', contradicts: 'border-danger/60 text-danger', inconclusive: 'border-evidence/60 text-evidence', contextual: '' })[s]
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-4">
    <Notice v-if="!inv.caseId">先在「案件」選擇或建立一個案件；在任何結果旁按「＋ 證據」即可收集到這裡。</Notice>
    <template v-else>
      <Notice v-if="err" kind="error">{{ err }}</Notice>
      <div class="flex flex-wrap items-center gap-2">
        <h2 class="mr-auto">「{{ inv.current?.title }}」的證據（{{ items.length }}）</h2>
        <label class="text-xs text-muted" for="ev-f">立場</label>
        <select id="ev-f" v-model="filter" class="field w-28"><option value="all">全部</option><option v-for="(l, k) in STANCE_LABEL" :key="k" :value="k">{{ l }}</option></select>
      </div>
      <p v-if="!items.length" class="text-muted">還沒有證據。到 EDA、統計、SQL、Python 或機器學習頁面，在結果旁按「＋ 證據」。</p>
      <article v-for="(e, i) in shown" :key="e.id" class="panel p-4" :data-tour="i === 0 ? 'evidence-card' : undefined">
        <header class="flex flex-wrap items-center gap-2">
          <span class="chip" :class="stanceClass(e.stance)">{{ STANCE_LABEL[e.stance] }}</span>
          <h3 class="min-w-0 flex-1 truncate">{{ e.title }}</h3>
          <span class="chip">{{ sourceLabel[e.source_type] ?? e.source_type }}</span>
          <span v-if="e.version_number" class="chip" :class="e.version_status === 'older_version' ? 'border-evidence/60 text-evidence' : ''"
                :title="e.version_status === 'older_version' ? '來自舊的資料版本，之後的清理可能改變結果' : '目前案件版本'">v{{ e.version_number }}{{ e.version_status === 'older_version' ? '（舊版本）' : '' }}</span>
          <span v-if="e.source_status === 'deleted'" class="chip border-danger/60 text-danger" title="原始結果已被刪除，只剩加入時的快照">來源已刪除</span>
        </header>
        <template v-if="editing !== e.id">
          <p v-if="e.claim" class="mt-2 font-medium">主張：{{ e.claim }}</p>
          <EvidenceSnapshot class="mt-2" :snapshot="e.snapshot" compact />
          <p v-if="e.interpretation" class="mt-2 whitespace-pre-wrap text-fg/85">{{ e.interpretation }}</p>
          <p class="mt-2 text-xs text-evidence">限制：{{ e.limitations.length ? e.limitations.join('；') : '未填' }}</p>
          <p v-if="e.hypothesis_id" class="mt-1 text-xs text-muted">對應假設：{{ hyps.find(h => h.id === e.hypothesis_id)?.text }}</p>
          <Notice v-if="e.stale" kind="warning" class="mt-2">這項證據來自舊資料版本；目前案件版本已改變，發布正式報告前需要重新執行或移除。</Notice>
          <div v-if="comparisons[e.id]" class="mt-2 rounded border border-line p-2 text-xs">
            <p class="font-medium">新舊證據比較：{{ comparisons[e.id].changed_count }} 個欄位改變</p>
            <ul class="mt-1 max-h-32 overflow-auto text-muted"><li v-for="c in comparisons[e.id].changes.slice(0, 12)" :key="c.path"><code>{{ c.path }}</code>：{{ JSON.stringify(c.old) }} → {{ JSON.stringify(c.new) }}</li></ul>
          </div>
          <div class="mt-3 flex flex-wrap gap-2 text-xs">
            <RouterLink v-if="e.snapshot.link && e.source_status === 'available'" :to="routeFor(e.snapshot.link.route, inv.caseId, e.snapshot.link.query)" class="btn !py-0.5" :data-tour="i === 0 ? 'evidence-source' : undefined">回到來源</RouterLink>
            <button class="btn !py-0.5" :data-tour="i === 0 ? 'evidence-edit' : undefined" @click="edit(e)">編輯解讀</button>
            <button v-if="rerunnable.has(e.source_type)" class="btn !py-0.5" :disabled="refreshing === e.id" @click="refresh(e, true)">{{ refreshing === e.id ? '執行中…' : '重新執行來源分析' }}</button>
            <button class="btn !py-0.5" :disabled="refreshing === e.id || e.source_status === 'deleted'" title="來源內容改變但不重跑分析時使用" @click="refresh(e, false)">更新快照</button>
            <button class="btn !py-0.5" @click="toggleHistory(e)">歷史{{ histories[e.id] ? '收合' : '' }}</button>
            <button class="btn !py-0.5" :disabled="i === 0 || filter !== 'all'" aria-label="上移" @click="move(e, -1)">↑</button>
            <button class="btn !py-0.5" :disabled="i === shown.length - 1 || filter !== 'all'" aria-label="下移" @click="move(e, 1)">↓</button>
            <button class="btn btn-danger !py-0.5" @click="remove(e)">移除</button>
            <span class="ml-auto text-muted">{{ e.source_type }} {{ e.source_id }} · {{ new Date(e.created_at).toLocaleString('zh-TW', { hour12: false }) }}</span>
          </div>
          <div v-if="histories[e.id]" class="mt-2 rounded bg-raised p-2 text-xs">
            <p class="font-medium">快照歷史（最新在前）</p>
            <ul class="mt-1 space-y-1"><li v-for="h in histories[e.id]" :key="h.revision">r{{ h.revision }} · {{ h.source_type }} {{ h.source_id }} · {{ h.dataset_version_id ?? '無資料版本' }} · {{ new Date(h.created_at).toLocaleString('zh-TW', { hour12: false }) }}<span v-if="h.change_summary?.changed_count !== undefined"> · {{ h.change_summary.changed_count }} 項變更</span></li></ul>
          </div>
          <CommentThread class="mt-2" resource-type="evidence" :resource-id="e.id" compact />
        </template>
        <form v-else class="mt-3 grid gap-3 md:grid-cols-2" @submit.prevent="save(e)">
          <div><label class="label" :for="`t-${e.id}`">標題</label><input :id="`t-${e.id}`" v-model="draft.title" class="field w-full" maxlength="300" /></div>
          <div class="flex gap-2">
            <div class="flex-1"><label class="label" :for="`s-${e.id}`">立場</label><select :id="`s-${e.id}`" v-model="draft.stance" class="field w-full"><option v-for="(l, k) in STANCE_LABEL" :key="k" :value="k">{{ l }}</option></select></div>
            <div class="flex-1"><label class="label" :for="`h-${e.id}`">對應假設</label><select :id="`h-${e.id}`" v-model="draft.hypothesis_id" class="field w-full"><option value="">（無）</option><option v-for="h in hyps" :key="h.id" :value="h.id">{{ h.text }}</option></select></div>
          </div>
          <div class="md:col-span-2"><label class="label" :for="`c-${e.id}`">主張</label><input :id="`c-${e.id}`" v-model="draft.claim" class="field w-full" /></div>
          <div class="md:col-span-2"><label class="label" :for="`i-${e.id}`">解讀（避免因果用語）</label><textarea :id="`i-${e.id}`" v-model="draft.interpretation" rows="3" class="field w-full" /></div>
          <div class="md:col-span-2"><label class="label" :for="`l-${e.id}`">限制（一行一項，至少寫一項）</label><textarea :id="`l-${e.id}`" v-model="draft.limitations" rows="2" class="field w-full" /></div>
          <div class="flex gap-2"><button class="btn btn-primary">儲存</button><button type="button" class="btn" @click="editing = null">取消</button></div>
        </form>
      </article>
    </template>
  </div>
</template>
