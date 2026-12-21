<script setup lang="ts">
// Phase 4 — SHAP global + local explanations for one experiment (background job; test rows never explained).
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '@/services/api'
import PlotChart from '@/components/charts/PlotChart.vue'
import AddToCase from '@/components/case/AddToCase.vue'
import Notice from '@/components/common/Notice.vue'
import type { PlotSpec } from '@/types'

const props = defineProps<{ experimentId: string }>()
const x = ref<Record<string, any> | null>(null)
const global = ref<Record<string, any> | null>(null)
const local = ref<Record<string, any> | null>(null)
const rows = ref<number[]>([])
const row = ref<number | null>(null)
const err = ref<string | null>(null)
let timer: number | undefined
onBeforeUnmount(() => clearInterval(timer))

async function init() {
  x.value = null; global.value = null; local.value = null; err.value = null
  const list = await api.get<Record<string, any>[]>(`/experiments/${props.experimentId}/explanations`)
  const done = list.find(l => l.status === 'completed')
  if (done) await poll(done.id)
}
watch(() => props.experimentId, init, { immediate: true })

async function start() {
  err.value = null
  try { const r = await api.post<Record<string, any>>(`/experiments/${props.experimentId}/explanations`, { sample_size: 300 }); await poll(r.id) } catch (e) { err.value = (e as Error).message }
}
async function poll(id: string) {
  x.value = await api.get(`/explanations/${id}`)
  clearInterval(timer)
  if (['queued', 'running'].includes(x.value?.status)) { timer = window.setInterval(() => poll(id), 1200); return }
  if (x.value?.status === 'completed') {
    global.value = await api.get(`/explanations/${id}/global`)
    rows.value = (await api.get<{ rows: number[] }>(`/experiments/${props.experimentId}/explainable-rows`)).rows
    row.value = rows.value[0] ?? null
    await loadOpts(id)
  }
}
async function explainRow() {
  if (!x.value || row.value === null) return
  try { local.value = await api.post(`/explanations/${x.value.id}/local`, { row_index: row.value }) } catch (e) { err.value = (e as Error).message }
}
const fmt = (v: unknown) => typeof v === 'number' ? Number(v.toPrecision(4)).toLocaleString() : String(v ?? '—')

// Phase 4: PDP / ICE and cohort comparison, on the same rows and model as the SHAP charts
interface Opts { pdp_columns: { column: string; kind: string }[]; cohort_columns: { column: string; kind: string; sensitive: boolean; distinct: number }[]; rows: number; target: string }
const opts = ref<Opts | null>(null)
const pdpFeature = ref('')
const pdpCentered = ref(false)
const pdpRes = ref<Record<string, any> | null>(null)
const cohortCol = ref('')
const cohortBins = ref(4)
const cohortAck = ref(false)
const cohortRes = ref<Record<string, any> | null>(null)
const busyX = ref<'pdp' | 'cohort' | null>(null)
const cohortMeta = computed(() => opts.value?.cohort_columns.find(c => c.column === cohortCol.value))
watch(cohortCol, () => { cohortAck.value = false })
async function loadOpts(id: string) {
  opts.value = await api.get<Opts>(`/explanations/${id}/options`)
  // start with the most important original column (by mean |SHAP|) that is a model input
  const ranked = ((global.value?.original_columns ?? []) as { column: string }[]).map(r => r.column)
  pdpFeature.value = ranked.find(c => opts.value!.pdp_columns.some(p => p.column === c)) ?? opts.value.pdp_columns[0]?.column ?? ''
  cohortCol.value = opts.value.cohort_columns.find(c => !c.sensitive && c.column !== opts.value!.target && c.kind === 'categorical' && c.distinct <= 12)?.column
    ?? opts.value.cohort_columns.find(c => !c.sensitive)?.column ?? ''
  pdpRes.value = null; cohortRes.value = null
}
async function runPdp() {
  if (!x.value || !pdpFeature.value) return
  busyX.value = 'pdp'; err.value = null
  try { pdpRes.value = await api.post(`/explanations/${x.value.id}/pdp`, { feature: pdpFeature.value, centered: pdpCentered.value }) } catch (e) { err.value = (e as Error).message } finally { busyX.value = null }
}
async function runCohorts() {
  if (!x.value || !cohortCol.value) return
  busyX.value = 'cohort'; err.value = null
  try {
    cohortRes.value = await api.post(`/explanations/${x.value.id}/cohorts`, { column: cohortCol.value, bins: cohortBins.value, acknowledge_sensitive: cohortAck.value })
  } catch (e) { err.value = (e as Error).message } finally { busyX.value = null }
}
const pct = (v: unknown) => typeof v === 'number' ? `${(v * 100).toFixed(1)}%` : '—'
</script>

<template>
  <section class="mt-5 border-t border-line pt-4">
    <div class="flex flex-wrap items-center gap-2"><h3 class="mr-auto">模型解釋（SHAP）</h3>
      <button class="btn !py-0.5 text-xs" :disabled="['queued', 'running'].includes(x?.status)" @click="start">{{ x ? '重新計算' : '計算 SHAP' }}</button></div>
    <Notice v-if="err" kind="error" class="mt-2">{{ err }}</Notice>
    <p v-if="x && ['queued', 'running'].includes(x.status)" class="mt-2 text-sm text-muted">計算中… {{ ((x.job?.progress ?? 0) * 100).toFixed(0) }}% {{ x.job?.stage ?? '' }}</p>
    <p v-if="x?.status === 'failed'" class="mt-2 text-sm text-danger">{{ x.error }}</p>
    <template v-if="global">
      <p class="mt-2 text-xs text-muted">{{ global.meta.explainer }} · 輸出 {{ global.meta.model_output }}<span v-if="global.meta.class"> · 類別 {{ global.meta.class }}</span> · 解釋 {{ global.meta.rows_explained }} 列（只用開發資料，測試列 0）· 背景 {{ global.meta.background_rows }} 列 · shap {{ global.meta.shap_version }} ·
        可加總誤差 {{ fmt(global.meta.additivity_max_error) }}{{ global.meta.additivity_ok ? '（通過）' : '（偏大）' }}</p>
      <Notice kind="warning" class="mt-2"><ul class="list-disc pl-5"><li v-for="c in global.meta.caveats" :key="c">{{ c }}</li></ul></Notice>
      <div class="mt-3 grid gap-3 xl:grid-cols-2">
        <div v-for="c in global.charts" :key="c.id" class="rounded border border-line/60 p-2">
          <div class="flex justify-end"><AddToCase source-type="chart" :source-id="c.id" :default-title="c.title" /></div>
          <PlotChart :spec="c.spec as PlotSpec" :height="340" />
        </div>
      </div>
      <div class="mt-4 flex flex-wrap items-end gap-2">
        <div><label class="label" for="xp-row">單筆解釋：開發資料列</label>
          <select id="xp-row" v-model.number="row" class="field w-40"><option v-for="r in rows" :key="r" :value="r">第 {{ r }} 列</option></select></div>
        <button class="btn" @click="explainRow">解釋這一列</button>
      </div>
      <div v-if="local" class="mt-3 grid gap-3 xl:grid-cols-[1fr_18rem]">
        <PlotChart :spec="local.chart as PlotSpec" :height="340" />
        <div class="text-xs">
          <p>基準 {{ fmt(local.base_value) }} → 預測 {{ fmt(local.prediction) }}（{{ local.model_output }}）</p>
          <table class="mt-2 w-full"><tbody><tr v-for="c in local.contributions.slice(0, 10)" :key="c.feature" class="border-t border-line/50">
            <td class="py-0.5 font-mono">{{ c.feature }}</td><td class="num text-right" :class="(c.shap ?? 0) > 0 ? 'text-evidence' : 'text-data'">{{ fmt(c.shap) }}</td></tr></tbody></table>
          <p class="mt-2 text-muted">{{ local.note }}</p>
        </div>
      </div>

      <section v-if="opts" class="mt-6 border-t border-line/60 pt-4" aria-labelledby="pdp-h">
        <h4 id="pdp-h" class="font-medium">部分相依（PDP／ICE）：這個欄位變大變小，模型預測怎麼變？</h4>
        <div class="mt-2 flex flex-wrap items-end gap-3 text-sm">
          <div><label class="label" for="pdp-f">欄位</label>
            <select id="pdp-f" v-model="pdpFeature" class="field w-52" :title="pdpFeature">
              <option v-for="c in opts.pdp_columns" :key="c.column" :value="c.column">{{ c.column }}（{{ c.kind === 'numeric' ? '數值' : '類別' }}）</option></select></div>
          <label class="flex items-center gap-1.5 text-xs" title="每條線都從 0 開始，比較變化幅度而不是絕對值"><input v-model="pdpCentered" type="checkbox" /> 置中（看變化量）</label>
          <button class="btn" :disabled="busyX === 'pdp' || !pdpFeature" @click="runPdp">{{ busyX === 'pdp' ? '計算中…' : '畫 PDP／ICE' }}</button>
        </div>
        <template v-if="pdpRes">
          <p class="mt-2 text-sm">{{ pdpRes.summary }}</p>
          <div class="mt-2 rounded border border-line/60 p-2"><PlotChart :spec="pdpRes.chart as PlotSpec" :height="360" /></div>
          <p class="mt-1 text-xs text-muted">{{ pdpRes.note }}</p>
        </template>
      </section>

      <section v-if="opts" class="mt-6 border-t border-line/60 pt-4" aria-labelledby="coh-h">
        <h4 id="coh-h" class="font-medium">分群比較：模型在哪一群表現比較差、依賴的特徵一樣嗎？</h4>
        <div class="mt-2 flex flex-wrap items-end gap-3 text-sm">
          <div><label class="label" for="coh-c">依這個欄位分群</label>
            <select id="coh-c" v-model="cohortCol" class="field w-56" :title="cohortCol">
              <option v-for="c in opts.cohort_columns" :key="c.column" :value="c.column">{{ c.sensitive ? '⚠ ' : '' }}{{ c.column }}（{{ c.kind === 'numeric' ? '數值' : `${c.distinct} 類` }}）</option></select></div>
          <div v-if="cohortMeta?.kind === 'numeric'"><label class="label" for="coh-b">分成幾群（依分位數）</label>
            <select id="coh-b" v-model.number="cohortBins" class="field w-24"><option v-for="b in [2, 3, 4, 5, 6]" :key="b" :value="b">{{ b }}</option></select></div>
          <button class="btn" :disabled="busyX === 'cohort' || !cohortCol || (cohortMeta?.sensitive && !cohortAck)" @click="runCohorts">{{ busyX === 'cohort' ? '計算中…' : '比較各群' }}</button>
        </div>
        <Notice v-if="cohortMeta?.sensitive" kind="warning" class="mt-2 text-xs">
          「{{ cohortCol }}」可能是敏感欄位（例如性別、年齡）。分群結果只描述模型在這批資料上的差異，不代表該群體的特性，請勿用於對個人或群體不利的決定。
          <label class="mt-1 flex items-center gap-1.5"><input v-model="cohortAck" type="checkbox" /> 我了解，仍要比較</label>
        </Notice>
        <template v-if="cohortRes">
          <ul v-if="cohortRes.findings.length" class="mt-2 list-disc space-y-0.5 pl-5 text-sm"><li v-for="f in cohortRes.findings" :key="f">{{ f }}</li></ul>
          <div class="mt-2 overflow-x-auto"><table class="w-full text-sm">
            <thead class="text-left text-xs text-muted"><tr><th class="pb-1 pr-3 font-normal">群組</th><th class="px-3 text-right font-normal">列數</th><th class="px-3 text-right font-normal">平均預測</th><th class="px-3 text-right font-normal">平均實際</th>
              <template v-if="cohortRes.task === 'classification'"><th class="px-3 text-right font-normal">準確率</th><th class="px-3 text-right font-normal" title="平均預測機率 − 實際比例；正數代表高估">校準差</th></template>
              <template v-else><th class="px-3 text-right font-normal">MAE</th><th class="px-3 text-right font-normal" title="平均（預測 − 實際）；正數代表高估">偏差</th></template>
              <th class="pl-3 font-normal">最依賴的特徵</th></tr></thead>
            <tbody>
              <tr v-for="r in [...cohortRes.cohorts, cohortRes.overall]" :key="r.cohort" class="border-t border-line/50" :class="r.cohort === '全部' ? 'font-medium' : ''">
                <td class="py-1 pr-3">{{ r.cohort }}<span v-if="r.small && r.cohort !== '全部'" class="ml-1 text-xs text-evidence" title="不到 30 列，數字不穩定">（樣本少）</span></td>
                <td class="num px-3 text-right">{{ r.n }}</td><td class="num px-3 text-right">{{ fmt(r.mean_prediction) }}</td>
                <td class="num px-3 text-right">{{ cohortRes.task === 'classification' ? pct(r.mean_actual) : fmt(r.mean_actual) }}</td>
                <template v-if="cohortRes.task === 'classification'"><td class="num px-3 text-right">{{ pct(r.accuracy) }}</td><td class="num px-3 text-right">{{ fmt(r.calibration_gap) }}</td></template>
                <template v-else><td class="num px-3 text-right">{{ fmt(r.mae) }}</td><td class="num px-3 text-right">{{ fmt(r.bias) }}</td></template>
                <td class="pl-3 text-xs">{{ r.top_features.join('、') }}</td></tr>
            </tbody></table></div>
          <div class="mt-3 grid gap-3 xl:grid-cols-2">
            <div v-for="c in cohortRes.charts" :key="c.id" class="rounded border border-line/60 p-2"><PlotChart :spec="c.spec as PlotSpec" :height="320" /></div>
          </div>
          <p class="mt-1 text-xs text-muted">{{ cohortRes.note }}</p>
        </template>
      </section>
    </template>
  </section>
</template>
