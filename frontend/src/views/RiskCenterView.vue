<script setup lang="ts">
import EvidenceTable from '@/components/case/EvidenceTable.vue'
import FixParamsForm from '@/components/case/FixParamsForm.vue'
import { computed, ref, watch } from 'vue'
import { api } from '@/services/api'
import { useInvestigation } from '@/stores/investigation'
import { useWorkspace } from '@/stores/workspace'
import { SEVERITY_ICON, SEVERITY_LABEL, type RiskFinding, type RiskList, type Severity } from '@/types/investigation'
import AddToCase from '@/components/case/AddToCase.vue'
import Notice from '@/components/common/Notice.vue'

const inv = useInvestigation()
const ws = useWorkspace()
const data = ref<RiskList | null>(null)
const err = ref<string | null>(null)
const busy = ref(false)
const status = ref<'open' | 'resolved' | 'dismissed' | 'all'>('open')
const dim = ref('all')
const fixing = ref<{ risk: RiskFinding; preview: Record<string, any>; params: Record<string, any>; confirm: boolean } | null>(null)
const scanMsg = ref<string | null>(null)

async function load() {
  if (!inv.caseId) { data.value = null; return }
  try { data.value = await api.get<RiskList>(`/cases/${inv.caseId}/risks`) } catch (e) { err.value = (e as Error).message }
}
watch(() => inv.caseId, load, { immediate: true })

async function scan() {
  busy.value = true; err.value = null; scanMsg.value = null
  try {
    data.value = await api.post<RiskList>(`/cases/${inv.caseId}/risk-scan`)
    const s = data.value.scan
    scanMsg.value = s ? `掃描完成：新發現 ${s.new}、重新出現 ${s.reopened}、已解決 ${s.resolved}` : null
    await inv.loadCurrent()
  } catch (e) { err.value = (e as Error).message } finally { busy.value = false }
}
async function act(r: RiskFinding, action: 'dismiss' | 'reopen' | 'resolve') {
  let note = ''
  if (action !== 'reopen') {
    note = prompt(action === 'dismiss' ? '為什麼這個問題可以保留？（會寫進報告的限制）' : '你怎麼處理了這個問題？') ?? ''
    if (!note.trim()) return
  }
  try { await api.patch(`/risks/${r.id}`, { action, note }); await load(); await inv.loadCurrent() } catch (e) { err.value = (e as Error).message }
}
async function previewFix(r: RiskFinding) {
  err.value = null
  try {
    const p = await api.post<Record<string, any>>(`/risks/${r.id}/fix`, {})
    fixing.value = { risk: r, preview: p, params: structuredClone(p.params ?? {}), confirm: false }
  } catch (e) { err.value = (e as Error).message }
}
async function repreview() {
  if (!fixing.value) return
  try { fixing.value.preview = await api.post(`/risks/${fixing.value.risk.id}/fix`, { params: fixing.value.params }) } catch (e) { err.value = (e as Error).message }
}
async function applyFix() {
  if (!fixing.value?.confirm) return
  busy.value = true
  try {
    const res = await api.post<{ version: { version_number: number }; scan: { resolved: number } }>(`/risks/${fixing.value.risk.id}/fix`, { apply: true, confirm: true, params: fixing.value.params })
    scanMsg.value = `已建立 v${res.version.version_number} 並重新掃描（解決 ${res.scan.resolved} 項）。原本的版本仍保留，可以在版本選單切回。`
    fixing.value = null
    await load(); await inv.loadCurrent(); await ws.refreshAfterChange()
  } catch (e) { err.value = (e as Error).message } finally { busy.value = false }
}

const items = computed(() => (data.value?.items ?? []).filter(r => (status.value === 'all' || r.status === status.value) && (dim.value === 'all' || r.dimension === dim.value)))
const firstPlainId = computed(() => items.value.find(r => r.check_code !== 'LEAK_TARGET_DERIVED')?.id)
const sevClass = (s: Severity) => ({ blocked: 'text-danger', error: 'text-danger', warning: 'text-evidence', info: 'text-muted' })[s]
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-4">
    <Notice v-if="!inv.caseId">先在「案件」選擇一個案件，風險中心會檢查它的資料版本與相關分析。</Notice>
    <template v-else>
      <Notice v-if="err" kind="error">{{ err }}</Notice>
      <Notice v-if="scanMsg" kind="ok">{{ scanMsg }}</Notice>
      <section class="panel flex flex-wrap items-center gap-4 p-5">
        <div class="mr-auto">
          <h2>「{{ inv.current?.title }}」的風險雷達</h2>
          <p class="mt-1 text-xs text-muted">{{ data?.last_scan_at ? `上次掃描 ${new Date(data.last_scan_at).toLocaleString('zh-TW', { hour12: false })}` : '尚未掃描' }} · {{ data?.note }}</p>
        </div>
        <button class="btn btn-primary" data-tour="risk-scan" :disabled="busy || !inv.current?.dataset_id" @click="scan">{{ busy ? '掃描中…' : '重新掃描' }}</button>
      </section>

      <section v-if="data" class="grid gap-3 sm:grid-cols-3 lg:grid-cols-6" data-tour="risk-dimensions">
        <button v-for="(d, k) in data.summary.by_dimension" :key="k" class="panel p-3 text-left" :class="dim === k ? 'border-evidence' : ''" :aria-pressed="dim === k" @click="dim = dim === k ? 'all' : String(k)">
          <p class="text-xs text-muted">{{ d.label }}</p><p class="num mt-1 text-xl" :class="d.open ? 'text-evidence' : ''">{{ d.open }}</p>
        </button>
      </section>

      <div class="flex flex-wrap items-center gap-2 text-sm">
        <span class="text-xs text-muted">狀態</span>
        <button v-for="s in (['open', 'resolved', 'dismissed', 'all'] as const)" :key="s" class="btn !py-0.5 text-xs" :class="status === s ? '!border-evidence text-evidence' : ''" @click="status = s">
          {{ { open: '未處理', resolved: '已解決', dismissed: '已保留', all: '全部' }[s] }}</button>
        <span v-if="data" class="ml-auto text-xs text-muted">未處理：⛔ {{ data.summary.open.blocked }} ✕ {{ data.summary.open.error }} ⚠ {{ data.summary.open.warning }} ℹ {{ data.summary.open.info }}</span>
      </div>

      <p v-if="data && !items.length" class="text-muted">{{ data.last_scan_at ? '這個篩選條件下沒有項目。' : '按「重新掃描」開始。' }}</p>
      <article v-for="r in items" :key="r.id" class="panel p-4" :data-tour="r.check_code === 'LEAK_TARGET_DERIVED' && r.status === 'open' ? 'risk-leak' : r.id === firstPlainId ? 'risk-item' : undefined">
        <header class="flex flex-wrap items-center gap-2">
          <span :class="sevClass(r.severity)" class="font-medium">{{ SEVERITY_ICON[r.severity] }} {{ SEVERITY_LABEL[r.severity] }}</span>
          <span class="chip">{{ r.dimension_label }}</span>
          <h3 class="min-w-0 flex-1">{{ r.title }}</h3>
          <span class="font-mono text-[11px] text-muted">{{ r.check_code }}</span>
        </header>
        <dl class="mt-2 grid gap-1 text-sm md:grid-cols-[6rem_1fr]">
          <dt class="text-muted">為什麼重要</dt><dd>{{ r.why }}</dd>
          <dt class="text-muted">建議</dt><dd>{{ r.recommendation }}</dd>
          <dt class="text-muted">如何確認</dt><dd>{{ r.revalidate }}</dd>
          <template v-if="r.resolution"><dt class="text-muted">處理紀錄</dt><dd>{{ r.resolution.note }}</dd></template>
        </dl>
        <details v-if="Object.keys(r.evidence ?? {}).length" class="mt-2 text-xs"><summary class="cursor-pointer text-muted">發現內容</summary><EvidenceTable class="mt-1" :evidence="r.evidence" /></details>
        <div class="mt-3 flex flex-wrap gap-2 text-xs">
          <button v-if="r.status === 'open' && r.auto_fixable" class="btn btn-primary !py-0.5" :data-tour="r.check_code === 'DQ_NUMBERS_WITH_UNITS' ? 'fix-units' : undefined" @click="previewFix(r)">預覽建議修正</button>
          <button v-if="r.status === 'open'" class="btn !py-0.5" @click="act(r, 'resolve')">標記已處理</button>
          <button v-if="r.status === 'open'" class="btn !py-0.5" @click="act(r, 'dismiss')">保留並說明</button>
          <button v-if="r.status !== 'open'" class="btn !py-0.5" @click="act(r, 'reopen')">重新開啟</button>
          <AddToCase source-type="risk_finding" :source-id="r.id" :default-title="r.title" />
        </div>
        <div v-if="fixing?.risk.id === r.id" class="mt-3 rounded border border-evidence/40 p-3 text-sm" data-tour="fix-preview">
          <p class="font-medium">修正預覽：{{ fixing.preview.method }}</p>
          <p v-if="fixing.preview.note" class="text-xs text-evidence">{{ fixing.preview.note }}</p>
          <p class="mt-1">影響 <span class="num">{{ fixing.preview.preview.affected_rows }}</span> 列（{{ ((fixing.preview.preview.affected_rate ?? 0) * 100).toFixed(1) }}%）<span v-if="fixing.preview.preview.high_impact" class="ml-2 text-evidence">高影響</span></p>
          <p class="label mt-2">參數（可以修改）</p>
          <FixParamsForm v-model="fixing.params" :method="fixing.preview.method" />
          <div class="mt-2 flex flex-wrap items-center gap-3">
            <button class="btn !py-0.5" @click="repreview">用修改後的參數重新預覽</button>
            <label class="text-xs" data-tour="fix-confirm"><input v-model="fixing.confirm" type="checkbox" class="mr-1" />我確認要建立新的資料版本（原版本保留）</label>
            <button class="btn btn-primary !py-0.5" data-tour="fix-apply" :disabled="!fixing.confirm || busy" @click="applyFix">套用修正</button>
            <button class="btn !py-0.5" @click="fixing = null">取消</button>
          </div>
        </div>
      </article>
    </template>
  </div>
</template>
