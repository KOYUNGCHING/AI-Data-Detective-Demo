<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import NeedDataset from '@/components/common/NeedDataset.vue'
import Notice from '@/components/common/Notice.vue'
import PlotChart from '@/components/charts/PlotChart.vue'
import AddToCase from '@/components/case/AddToCase.vue'
import { useAgentDock } from '@/stores/agentDock'
import Term from '@/components/guide/Term.vue'

const dock = useAgentDock()

interface TestInfo { name: string; label: string; needs: Record<string, string> }
const ws = useWorkspace()
const tests = ref<TestInfo[]>([])
const test = ref('welch')
const params = ref<Record<string, any>>({})
const alpha = ref(0.05)
const result = ref<Record<string, any> | null>(null)
const err = ref<string | null>(null)
const busy = ref(false)

const route = useRoute()
onMounted(async () => {
  tests.value = await api.get<TestInfo[]>('/statistics/tests')
  if (typeof route.query.run === 'string') { // deep link from the evidence board: /statistics?run=an_…
    try {
      const r = await api.get<Record<string, any>>(`/analysis-runs/${route.query.run}`)
      test.value = String(r.type ?? '').replace('stat:', '') || test.value
      setTimeout(() => { result.value = r; params.value = { ...(r.params?.params ?? {}) } })
    } catch (e) { err.value = (e as Error).message }
  }
})
const info = computed(() => tests.value.find(t => t.name === test.value))
watch(test, () => { params.value = {}; result.value = null })

const LABELS: Record<string, string> = { value_column: '數值欄位', group_column: '分組欄位', x: 'X', y: 'Y', mu: '比較值 μ₀', success: '算作「成功」的值', p0: '比較的比例 p₀' }
const TEXT_PARAMS = new Set(['success'])
const NUMBER_PARAMS = new Set(['mu', 'p0'])

// ---- method selector (spec §28)
const sel = ref({ question: 'difference', outcome: 'numeric', predictor: '', groups: 2, paired: false, controls: false, small_sample: false })
const rec = ref<Record<string, any> | null>(null)
async function recommendMethod() {
  try { rec.value = await api.post('/statistics/recommend', { ...sel.value, predictor: sel.value.predictor || null }) } catch (e) { err.value = (e as Error).message }
}
function useTest(name: string) { if (tests.value.some(t => t.name === name)) test.value = name }

// ---- multiple testing (spec §27.1)
const history = ref<{ id: string; type: string; created_at: string }[]>([])
const adjIds = ref<string[]>([])
const adjMethod = ref('holm')
const adjusted = ref<Record<string, any> | null>(null)
async function loadHistory() {
  if (!ws.datasetId) return
  history.value = (await api.get<{ id: string; type: string; created_at: string }[]>('/analysis-runs', { dataset_id: ws.datasetId, limit: 100 })).filter(r => r.type.startsWith('stat:'))
}
watch(() => ws.datasetId, loadHistory, { immediate: true })
async function adjust() {
  try { adjusted.value = await api.post('/statistics/adjust', { run_ids: adjIds.value, method: adjMethod.value }) } catch (e) { err.value = (e as Error).message }
}

async function run() {
  busy.value = true; err.value = null
  const body: Record<string, any> = { ...params.value, alpha: alpha.value }
  if (test.value === 'ttest_one') body.mu = Number(params.value.mu ?? 0)
  if (params.value.p0 !== undefined && params.value.p0 !== '') body.p0 = Number(params.value.p0)
  if (params.value.robust) body.robust = 'HC3'
  if (params.value.groups) body.groups = String(params.value.groups).split(',').map((s: string) => s.trim()).filter(Boolean)
  try {
    result.value = await api.post('/statistics/runs', { dataset_id: ws.datasetId, version_id: ws.versionId, test: test.value, params: body })
  } catch (e) { err.value = (e as Error).message; result.value = null } finally { busy.value = false; loadHistory() }
}
const fmt = (v: unknown) => typeof v === 'number' ? (Math.abs(v) < 1e-4 && v !== 0 ? v.toExponential(3) : Number(v.toPrecision(5)).toString()) : v === null || v === undefined ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v)
</script>

<template>
  <NeedDataset>
    <div class="mx-auto grid max-w-6xl gap-5 lg:grid-cols-[20rem_1fr]">
      <section class="panel p-5" data-tour="stat-form">
        <h2>檢定設定</h2>
        <form class="mt-3 space-y-3" @submit.prevent="run">
          <div><label class="label" for="t">方法</label>
            <select id="t" v-model="test" class="field w-full"><option v-for="t in tests" :key="t.name" :value="t.name">{{ t.label }}</option></select></div>
          <template v-if="info">
            <div v-for="(kind, key) in info.needs" :key="key">
              <label class="label" :for="`p-${key}`">{{ LABELS[key] ?? key }} <span class="text-muted/70">· {{ kind }}</span></label>
              <input v-if="NUMBER_PARAMS.has(String(key))" :id="`p-${key}`" v-model="params[key]" type="number" step="any" class="field w-full" />
              <input v-else-if="TEXT_PARAMS.has(String(key))" :id="`p-${key}`" v-model="params[key]" class="field w-full" placeholder="例如 Yes（留白＝自動）" />
              <select v-else-if="kind.startsWith('list')" :id="`p-${key}`" v-model="params[key]" multiple class="field h-28 w-full font-mono text-xs">
                <option v-for="c in ws.columns" :key="c">{{ c }}</option></select>
              <select v-else :id="`p-${key}`" v-model="params[key]" class="field w-full font-mono text-xs">
                <option value="" disabled>選擇欄位</option><option v-for="c in ws.columns" :key="c">{{ c }}</option></select>
            </div>
            <label v-if="test === 'linear_regression'" class="flex items-center gap-2 text-xs"><input v-model="params.robust" type="checkbox" /> 使用 HC3 穩健標準誤</label>
            <div v-if="['logistic_regression', 'mcnemar'].includes(test)"><label class="label" for="p-succ">算作「成功」的值（選填）</label><input id="p-succ" v-model="params.success" class="field w-full" placeholder="例如 Yes" /></div>
            <div v-if="'group_column' in info.needs && info.needs.group_column.includes('2 groups')">
              <label class="label" for="grp">比較的兩組（選填，逗號分隔）</label><input id="grp" v-model="params.groups" class="field w-full" placeholder="例如 Yes, No" />
            </div>
          </template>
          <div><label class="label" for="a">顯著水準 α</label><input id="a" v-model.number="alpha" type="number" step="any" min="0.001" max="0.2" class="field w-24" /></div>
          <button class="btn btn-primary w-full justify-center" :disabled="busy">執行檢定</button>
        </form>
      </section>

      <section class="panel min-w-0 p-5 lg:col-start-1 lg:row-start-2" data-tour="stat-selector">
        <h2>方法選擇器</h2>
        <p class="mt-1 text-xs text-muted">描述研究設計，系統會建議方法、替代方法與必要條件；可以忽略建議手動選擇。</p>
        <div class="mt-3 space-y-2 text-sm">
          <div><label class="label" for="q-q">研究問題</label><select id="q-q" v-model="sel.question" class="field w-full">
            <option value="difference">比較組間差異</option><option value="proportion">比較比例</option><option value="association">兩個變數的關聯</option>
            <option value="prediction">用多個變數解釋結果</option><option value="time_to_event">事件發生時間</option></select></div>
          <div class="flex gap-2">
            <div class="flex-1"><label class="label" for="q-o">結果變數</label><select id="q-o" v-model="sel.outcome" class="field w-full"><option value="numeric">數值</option><option value="binary">是／否</option><option value="categorical">類別</option></select></div>
            <div class="flex-1"><label class="label" for="q-g">組數</label><input id="q-g" v-model.number="sel.groups" type="number" min="1" max="50" class="field w-full" /></div>
          </div>
          <div v-if="sel.question === 'association'"><label class="label" for="q-p">解釋變數</label><select id="q-p" v-model="sel.predictor" class="field w-full"><option value="numeric">數值</option><option value="categorical">類別</option></select></div>
          <label class="mr-3 text-xs"><input v-model="sel.paired" type="checkbox" /> 配對／重複量測</label>
          <label class="mr-3 text-xs"><input v-model="sel.controls" type="checkbox" /> 需要控制其他變數</label>
          <label class="text-xs"><input v-model="sel.small_sample" type="checkbox" /> 樣本很小</label>
          <button class="btn w-full justify-center" @click="recommendMethod">建議方法</button>
        </div>
        <div v-if="rec" class="mt-3 space-y-2 text-sm" data-tour="stat-recommendation">
          <p class="text-xs text-evidence">建議</p>
          <button v-for="r in rec.recommended" :key="r.test" class="block w-full rounded border border-evidence/40 p-2 text-left hover:bg-raised" :disabled="!r.available" @click="useTest(r.test)">
            <span class="font-medium">{{ r.label }}</span><br /><span class="text-xs text-muted">{{ r.why }}</span></button>
          <template v-if="rec.alternatives.length"><p class="text-xs text-muted">替代方法</p>
            <button v-for="r in rec.alternatives" :key="r.test" class="block w-full rounded border border-line p-2 text-left text-xs hover:bg-raised" :disabled="!r.available" @click="useTest(r.test)">{{ r.label }}：{{ r.why }}</button></template>
          <p v-for="r in rec.not_suitable" :key="r.test" class="text-xs text-muted">不適用：{{ r.test }} — {{ r.why }}</p>
          <ul class="list-disc pl-5 text-xs text-fg/80"><li v-for="x in rec.requirements" :key="x">{{ x }}</li></ul>
        </div>
      </section>

      <section class="panel min-w-0 p-5 lg:col-start-2 lg:row-span-2 lg:row-start-1">
        <Notice v-if="err" kind="error">{{ err }}</Notice>
        <p v-else-if="!result" class="text-muted">選擇方法與變數後執行。結果會列出假設檢查、效果量與限制，不會只給一個 p 值。</p>
        <template v-if="result">
          <div class="flex flex-wrap items-center gap-2" data-tour="stat-result"><h2 class="mr-auto">{{ result.method }}</h2><button class="btn !py-0.5 text-xs" title="請統計顧問用白話解讀這個結果" @click="dock.ask(`幫我解讀這個 ${result.method} 的結果`, { agent: 'stats', analysis_id: result.id })">📐 請統計顧問解讀</button><AddToCase data-tour="stat-add-evidence" source-type="analysis_run" :source-id="result.id" :default-title="`${result.method}`" /></div>
          <p class="mt-1 text-xs text-muted">樣本數：<span class="num">{{ fmt(result.sample_size) }}</span> · 變數：<span class="font-mono">{{ fmt(result.variables) }}</span></p>
          <p class="mt-4 border-l-2 border-evidence pl-3 text-[15px] leading-relaxed">{{ result.interpretation }}</p>
          <dl class="mt-5 grid grid-cols-2 gap-4 sm:grid-cols-4">
            <div><dt class="text-xs text-muted">檢定統計量</dt><dd class="num mt-0.5">{{ fmt(result.test_statistic) }}</dd></div>
            <div><dt class="text-xs text-muted"><Term k="p_value">p 值</Term></dt><dd class="num mt-0.5" :class="result.p_value !== null && result.p_value < alpha ? 'text-evidence' : ''">{{ fmt(result.p_value) }}</dd></div>
            <div v-if="result.effect_size"><dt class="text-xs text-muted"><Term k="effect_size">效果量</Term>（{{ result.effect_size.name }}）</dt><dd class="num mt-0.5">{{ fmt(result.effect_size.value) }}<span v-if="result.effect_size.magnitude" class="ml-1 text-xs text-muted">{{ result.effect_size.magnitude }}</span></dd></div>
            <div v-if="result.confidence_interval"><dt class="text-xs text-muted">{{ (result.confidence_interval.level * 100).toFixed(0) }}% CI · {{ result.confidence_interval.of }}</dt><dd class="num mt-0.5">[{{ fmt(result.confidence_interval.lower) }}, {{ fmt(result.confidence_interval.upper) }}]</dd></div>
          </dl>
          <h3 class="mt-6">假設檢查</h3>
          <ul class="mt-2 space-y-1 text-sm">
            <li v-for="a in result.assumptions" :key="a.name" class="flex gap-2">
              <span class="w-5 text-center" :class="a.passed === true ? 'text-ok' : a.passed === false ? 'text-danger' : a.warning ? 'text-evidence' : 'text-muted'" :aria-label="a.passed === true ? '通過' : a.passed === false ? '未通過' : a.warning ? '需留意' : '需人工判斷'">{{ a.passed === true ? '✓' : a.passed === false ? '✕' : a.warning ? '⚠' : '?' }}</span>
              <span>{{ a.name }} <span class="text-muted">— {{ a.detail }}</span></span>
            </li>
          </ul>
          <p class="mt-3 text-xs text-muted">
            <span v-if="result.formula" class="mr-3 font-mono">{{ result.formula }}</span>
            <span v-if="result.df" class="mr-3">自由度：{{ fmt(result.df) }}</span>
            <span v-if="result.robust_se" class="mr-3">穩健標準誤：{{ result.robust_se }}</span>
            <span v-if="result.missing_handling">缺值處理：{{ result.missing_handling.note }}</span>
          </p>
          <template v-if="result.post_hoc">
            <h3 class="mt-6">事後比較（{{ result.post_hoc.adjustment }}）</h3>
            <Notice v-if="!result.post_hoc.run" kind="warning" class="mt-2">{{ result.post_hoc.skipped_reason }}</Notice>
            <table v-else class="mt-2 w-full text-sm">
              <thead class="text-left text-xs text-muted"><tr><th class="font-normal">比較</th><th class="text-right font-normal">差異</th><th class="text-right font-normal">原始 p</th><th class="text-right font-normal">校正後 p</th><th class="text-right font-normal">CI</th></tr></thead>
              <tbody><tr v-for="pr in result.post_hoc.pairs" :key="pr.a + pr.b" class="border-t border-line/50">
                <td class="py-1">{{ pr.a }} vs {{ pr.b }}</td><td class="num text-right">{{ fmt(pr.diff ?? pr.z) }}</td><td class="num text-right text-muted">{{ fmt(pr.p_raw) }}</td>
                <td class="num text-right" :class="pr.p_adj !== null && pr.p_adj < alpha ? 'text-evidence' : ''">{{ fmt(pr.p_adj) }}</td>
                <td class="num text-right">{{ pr.ci_lower !== undefined ? `[${fmt(pr.ci_lower)}, ${fmt(pr.ci_upper)}]` : '—' }}</td></tr></tbody>
            </table>
          </template>
          <table v-if="result.coefficients && result.coefficients[0]?.odds_ratio !== undefined" class="mt-5 w-full text-sm">
            <thead class="text-left text-xs text-muted"><tr><th class="font-normal">項目</th><th class="text-right font-normal">勝算比 OR</th><th class="text-right font-normal">p</th><th class="text-right font-normal">OR 的 CI</th></tr></thead>
            <tbody><tr v-for="c in result.coefficients" :key="c.term" class="border-t border-line/50">
              <td class="py-1 font-mono text-[12.5px]">{{ c.term }}</td><td class="num text-right">{{ fmt(c.odds_ratio) }}</td><td class="num text-right">{{ fmt(c.p_value) }}</td>
              <td class="num text-right">[{{ fmt(c.or_lower) }}, {{ fmt(c.or_upper) }}]</td></tr></tbody>
          </table>
          <table v-else-if="result.coefficients" class="mt-5 w-full text-sm">
            <thead class="text-left text-xs text-muted"><tr><th class="font-normal">項目</th><th class="text-right font-normal">係數</th><th class="text-right font-normal">SE</th><th class="text-right font-normal">p</th><th class="text-right font-normal">95% CI</th></tr></thead>
            <tbody><tr v-for="c in result.coefficients" :key="c.term" class="border-t border-line/50">
              <td class="py-1 font-mono text-[12.5px]">{{ c.term }}</td><td class="num text-right">{{ fmt(c.coef) }}</td><td class="num text-right">{{ fmt(c.std_err) }}</td>
              <td class="num text-right">{{ fmt(c.p_value) }}</td><td class="num text-right">[{{ fmt(c.ci_lower) }}, {{ fmt(c.ci_upper) }}]</td></tr></tbody>
          </table>
          <template v-if="result.alternatives?.length">
            <h3 class="mt-6">穩健性檢查</h3>
            <table class="mt-2 w-full text-sm">
              <thead class="text-left text-xs text-muted"><tr><th class="font-normal">方法</th><th class="text-right font-normal">統計量</th><th class="text-right font-normal">p 值</th><th class="pl-4 font-normal">說明</th></tr></thead>
              <tbody><tr v-for="alt in result.alternatives" :key="alt.name" class="border-t border-line/50">
                <td class="py-1">{{ alt.name }}</td><td class="num text-right">{{ fmt(alt.statistic) }}</td>
                <td class="num text-right" :class="alt.p_value !== null && alt.p_value < alpha ? 'text-evidence' : ''">{{ fmt(alt.p_value) }}</td>
                <td class="pl-4 text-muted">{{ alt.detail }}</td></tr></tbody>
            </table>
          </template>
          <template v-if="result.charts?.length">
            <h3 class="mt-6">診斷圖</h3>
            <div class="mt-2 grid gap-3 xl:grid-cols-2">
              <div v-for="c in result.charts" :key="c.id ?? c.title" class="rounded border border-line/60 p-2">
                <div v-if="c.id" class="flex justify-end"><AddToCase source-type="chart" :source-id="c.id" :default-title="c.title" /></div>
                <PlotChart :spec="c.spec" :height="280" />
              </div>
            </div>
          </template>
          <h3 class="mt-6">限制</h3>
          <ul class="mt-2 list-disc space-y-1 pl-5 text-sm text-fg/80"><li v-for="l in result.limitations" :key="l">{{ l }}</li><li v-if="result.causal_caveat">{{ result.causal_caveat }}</li></ul>
          <p v-if="result.reproducibility" class="mt-3 text-[11px] text-muted">scipy {{ result.reproducibility.scipy }} · statsmodels {{ result.reproducibility.statsmodels }} · α = {{ result.reproducibility.alpha }}</p>
        </template>
      </section>

      <section class="panel min-w-0 p-5 lg:col-span-2">
        <h2><Term k="multiple_testing">多重比較校正</Term></h2>
        <p class="mt-1 text-xs text-muted">選擇這份資料上做過的檢定，同時顯示原始與校正後的 p 值。Holm 控制整體錯誤率；Benjamini-Hochberg 控制錯誤發現率、比較不保守。</p>
        <div class="mt-3 flex flex-wrap items-end gap-3">
          <select v-model="adjIds" multiple class="field h-28 min-w-[20rem] flex-1 text-xs" aria-label="選擇檢定">
            <option v-for="h in history" :key="h.id" :value="h.id">{{ h.type.replace('stat:', '') }} · {{ new Date(h.created_at).toLocaleString('zh-TW', { hour12: false }) }} · {{ h.id }}</option>
          </select>
          <div><label class="label" for="adj-m">方法</label><select id="adj-m" v-model="adjMethod" class="field"><option value="holm">Holm</option><option value="fdr_bh">Benjamini-Hochberg</option><option value="bonferroni">Bonferroni</option></select></div>
          <button class="btn" :disabled="adjIds.length < 2" @click="adjust">校正</button>
        </div>
        <table v-if="adjusted" class="mt-3 w-full text-sm">
          <thead class="text-left text-xs text-muted"><tr><th class="font-normal">檢定</th><th class="font-normal">變數</th><th class="text-right font-normal">原始 p</th><th class="text-right font-normal">校正後 p（{{ adjusted.method_label }}）</th></tr></thead>
          <tbody><tr v-for="r in adjusted.rows" :key="r.run_id ?? r.label" class="border-t border-line/50">
            <td class="py-1">{{ r.label }}</td><td class="font-mono text-xs">{{ fmt(r.variables) }}</td>
            <td class="num text-right" :class="r.significant_raw ? 'text-evidence' : ''">{{ fmt(r.p_value) }}</td>
            <td class="num text-right" :class="r.significant_adjusted ? 'text-evidence' : ''">{{ fmt(r.p_adjusted) }}</td></tr></tbody>
        </table>
      </section>
    </div>
  </NeedDataset>
</template>
