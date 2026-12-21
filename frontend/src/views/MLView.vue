<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import type { ChartArtifact, Experiment, ModelInfo } from '@/types'
import NeedDataset from '@/components/common/NeedDataset.vue'
import Notice from '@/components/common/Notice.vue'
import ParamForm from '@/components/ml/ParamForm.vue'
import AutoMLPanel from '@/components/ml/AutoMLPanel.vue'
import ExplainPanel from '@/components/ml/ExplainPanel.vue'
import PlotChart from '@/components/charts/PlotChart.vue'
import AddToCase from '@/components/case/AddToCase.vue'
import { useAgentDock } from '@/stores/agentDock'
import { useInvestigation } from '@/stores/investigation'
import { fmtMetric, hasOutliers, withRange, type RangeMode } from '@/utils/chartRange'

const ws = useWorkspace()
const route = useRoute()
const TASKS = [
  { id: 'classification', label: '分類' }, { id: 'regression', label: '迴歸' },
  { id: 'clustering', label: '分群' }, { id: 'anomaly_detection', label: '異常偵測' },
]
const SPLITS = [
  { id: 'holdout', label: 'Train / Validation' }, { id: 'stratified_kfold', label: 'Stratified K-Fold' },
  { id: 'kfold', label: 'K-Fold' }, { id: 'group_kfold', label: 'Group K-Fold' }, { id: 'timeseries', label: 'TimeSeriesSplit' },
]

const models = ref<ModelInfo[]>([])
const task = ref('classification')
const target = ref('')
const features = ref<string[]>([])
const featureSets = ref<{ id: string; name: string; version: number; output_columns: string[]; source_columns: string[]; stateful: boolean; target: string | null }[]>([])
const featureSetId = ref<string>(typeof route.query.feature_set === 'string' ? route.query.feature_set : '')
const featureSet = computed(() => featureSets.value.find(f => f.id === featureSetId.value))
const modelId = ref('')
const hp = ref<Record<string, any>>({})
const split = ref({ strategy: 'stratified_kfold', test_size: 0.2, validation_size: 0.2, n_splits: 5, group_column: '', time_column: '' })
const seed = ref(42)
const name = ref('')
const formErr = ref<string | null>(null)

const experiments = ref<Experiment[]>([])
const selected = ref<Experiment | null>(null)
const dock = useAgentDock()
const compareIds = ref<string[]>([])
const comparison = ref<Record<string, any> | null>(null)
const actionErr = ref<string | null>(null)
let timer: number | undefined

onMounted(async () => {
  models.value = (await api.get<{ models: ModelInfo[] }>('/models/catalog')).models; pickDefaultModel()
  if (typeof route.query.experiment === 'string') select(route.query.experiment).catch(e => { actionErr.value = (e as Error).message }) // deep link
})
onBeforeUnmount(() => clearInterval(timer))

const supervised = computed(() => ['classification', 'regression'].includes(task.value))
const taskModels = computed(() => models.value.filter(m => m.task_type === task.value))
const model = computed(() => models.value.find(m => m.id === modelId.value))

function pickDefaultModel() {
  modelId.value = taskModels.value.find(m => m.available)?.id ?? ''
  if (task.value === 'regression' && split.value.strategy === 'stratified_kfold') split.value.strategy = 'kfold'
  if (task.value === 'classification' && split.value.strategy === 'kfold') split.value.strategy = 'stratified_kfold'
}
watch(task, () => { pickDefaultModel(); if (!supervised.value) target.value = '' })
watch(model, m => { hp.value = Object.fromEntries((m?.parameters ?? []).map(p => [p.name, p.default])) })
watch(() => ws.versionId, () => {
  const ov = ws.version?.semantic_overrides ?? {}
  features.value = ws.columns.filter(c => ov[c] !== 'identifier' && !/(^id$|_id$)/i.test(c))
  loadExperiments()
  loadFeatureSets()
}, { immediate: true })

async function loadFeatureSets() {
  if (!ws.datasetId) return
  try { featureSets.value = await api.get('/features/sets', { dataset_id: ws.datasetId }) } catch { featureSets.value = [] }
  const missing = featureSetId.value && !featureSets.value.find(f => f.id === featureSetId.value)
  if (missing) featureSetId.value = ''
  if (featureSet.value?.target && !target.value) target.value = featureSet.value.target
}
watch(target, t => { features.value = features.value.filter(f => f !== t) })

// R-11: a case that predicts something sets the task, target and (if given) the features; you can still change them
const inv = useInvestigation()
const caseNote = ref<string | null>(null)
function inferTask(col: string): 'regression' | 'classification' {
  const dtype = ws.version?.schema.find(c => c.name === col)?.dtype ?? ''
  return /int|float|double|decimal|number/i.test(dtype) && !/bool/i.test(dtype) ? 'regression' : 'classification'
}
watch([() => inv.current?.id, () => ws.versionId], () => {
  const c = inv.current
  if (!c?.target_column || !ws.columns.includes(c.target_column)) { caseNote.value = null; return }
  task.value = inferTask(c.target_column)
  target.value = c.target_column
  const focus = (c.focus_columns ?? []).filter(x => ws.columns.includes(x) && x !== c.target_column)
  if (focus.length >= 2) features.value = focus
  caseNote.value = `已依案件「${c.title}」預設：${TASKS.find(t => t.id === task.value)?.label}、目標 ${c.target_column}${focus.length >= 2 ? '、特徵用案件的關注欄位' : ''}（都可以改）`
}, { immediate: true })

// R-10: warnings before training — target codes, leakage suspects (unticked by default), data quality, open case risks
interface PreIssue { code: string; severity: 'error' | 'warning' | 'info'; title: string; detail: string; action?: { page: string } }
const pre = ref<{ issues: PreIssue[]; leakage_features: string[]; blocking: boolean } | null>(null)
const ack = ref(false)
const autoExcluded = ref<string[]>([])
let preTimer: number | undefined
watch([task, target, features, () => ws.versionId], () => { clearTimeout(preTimer); preTimer = window.setTimeout(runPreflight, 450) }, { deep: true })
async function runPreflight() {
  if (!ws.datasetId || (supervised.value && !target.value) || !features.value.length) { pre.value = null; return }
  try {
    const r = await api.post<NonNullable<typeof pre.value>>('/experiments/preflight', {
      dataset_id: ws.datasetId, version_id: ws.versionId, task_type: task.value, target: supervised.value ? target.value : null,
      features: features.value, case_id: inv.caseId ?? null })
    const newly = r.leakage_features.filter(f => features.value.includes(f) && !autoExcluded.value.includes(f))
    if (newly.length) { autoExcluded.value.push(...newly); features.value = features.value.filter(f => !newly.includes(f)); return }
    pre.value = r
    ack.value = false
  } catch { pre.value = null }
}
const SEV_CLASS = { error: 'border-danger', warning: 'border-evidence', info: 'border-line' }

async function loadExperiments() {
  if (!ws.datasetId) return
  experiments.value = await api.get<Experiment[]>('/experiments', { dataset_id: ws.datasetId })
  if (selected.value) await select(selected.value.id, false)
  const pending = experiments.value.some(e => ['queued', 'running'].includes(e.status))
  clearInterval(timer)
  if (pending) timer = window.setInterval(loadExperiments, 1500)
}

async function select(id: string, scroll = true) {
  selected.value = await api.get<Experiment>(`/experiments/${id}`)
  if (scroll) document.getElementById('exp-detail')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

async function createAndRun() {
  formErr.value = null
  const params = Object.fromEntries(Object.entries(hp.value).map(([k, v]) => [k, v === '' ? null : v]))
  const s = { ...split.value, group_column: split.value.group_column || null, time_column: split.value.time_column || null }
  try {
    const e = await api.post<Experiment>('/experiments', {
      name: name.value || null, dataset_id: ws.datasetId, version_id: ws.versionId, task_type: task.value,
      target: supervised.value ? target.value : null, features: features.value, feature_set_id: featureSetId.value || null, model_id: modelId.value, params, split: s, seed: seed.value,
      acknowledge_leakage: !!(pre.value?.blocking && ack.value),
    })
    await api.post(`/experiments/${e.id}/run`)
    name.value = ''
    await loadExperiments()
    await select(e.id)
  } catch (err) { formErr.value = (err as Error).message }
}

async function act(fn: () => Promise<unknown>) {
  actionErr.value = null
  try { await fn(); await loadExperiments() } catch (e) { actionErr.value = (e as Error).message }
}
const cancel = (e: Experiment) => act(() => api.post(`/jobs/${e.job_id}/cancel`))
const finalTest = (e: Experiment) => {
  if (!confirm('最終測試集只能評估一次。評估後不應再根據測試結果調參。確定執行？')) return
  return act(() => api.post(`/experiments/${e.id}/final-test`, { approve: true }))
}
async function cloneWith(e: Experiment) {
  const m = prompt(`複製「${e.name}」並更換模型（保留相同的切分、特徵與 seed）。輸入模型 ID：\n${taskModels.value.length ? models.value.filter(x => x.task_type === e.task_type && x.available).map(x => x.id).join(', ') : ''}`, e.model_id)
  if (!m) return
  await act(async () => {
    const c = await api.post<Experiment>(`/experiments/${e.id}/clone`, { model_id: m })
    await api.post(`/experiments/${c.id}/run`)
    selected.value = c
  })
}
async function compare() {
  actionErr.value = null
  try { comparison.value = await api.post('/experiments/compare', { experiment_ids: compareIds.value }) } catch (e) { actionErr.value = (e as Error).message }
}

const primary = (e: Experiment) => {
  const pm = e.config.primary_metric
  const v = e.metrics?.validation?.[pm] ?? e.metrics?.unsupervised?.[pm]
  return typeof v === 'number' ? v.toFixed(3) : '—'
}
const metricRows = computed(() => {
  const m = selected.value?.metrics
  if (!m) return []
  const val = m.validation ?? m.unsupervised ?? {}
  return Object.entries(val).filter(([, v]) => typeof v === 'number').map(([k, v]) => ({
    k, v: v as number, sd: m.validation_std?.[k] as number | null, tr: m.train?.[k] as number | null, test: m.test?.[k] as number | null,
    base: m.baseline?.[k] as number | null,
  }))
})
const charts = computed<ChartArtifact[]>(() => selected.value?.charts ?? [])
const f = fmtMetric
// R-12: extreme values squash the charts — default to the 1–99 percentile range, with "all" and log-scale options
const rangeMode = ref<RangeMode>('p99')
const anyOutliers = computed(() => charts.value.some(c => hasOutliers(c.spec)))
const shownCharts = computed(() => charts.value.map(c => ({ ...c, spec: withRange(c.spec, rangeMode.value) })))
const statusClass = (s: string) => s === 'completed' ? 'text-ok' : s === 'failed' ? 'text-danger' : s === 'cancelled' ? 'text-muted' : 'text-evidence'
</script>

<template>
  <NeedDataset>
    <div class="mx-auto grid max-w-7xl gap-5 xl:grid-cols-[23rem_1fr]">
      <section class="panel h-fit p-5">
        <h2>新實驗</h2>
        <form class="mt-3 space-y-3" @submit.prevent="createAndRun">
          <div role="radiogroup" aria-label="任務類型" class="grid grid-cols-4 gap-1">
            <button v-for="t in TASKS" :key="t.id" type="button" role="radio" :aria-checked="task === t.id"
                    class="rounded border px-1 py-1.5 text-xs" :class="task === t.id ? 'border-evidence text-evidence' : 'border-line text-muted hover:border-muted'"
                    @click="task = t.id">{{ t.label }}</button>
          </div>
          <div v-if="supervised"><label class="label" for="target">目標欄位</label>
            <select id="target" v-model="target" class="field w-full font-mono text-xs" required><option value="" disabled>選擇要預測的欄位</option><option v-for="c in ws.columns" :key="c">{{ c }}</option></select></div>
          <Notice v-else>非監督式任務不使用標籤；異常分數代表「不尋常」，不等於已確認的詐欺或錯誤。</Notice>
          <p v-if="caseNote" class="text-xs text-evidence">{{ caseNote }}</p>
          <div><label class="label" for="feats">特徵欄位（{{ features.length }}）</label>
            <select id="feats" v-model="features" multiple class="field h-32 w-full font-mono text-xs">
              <option v-for="c in ws.columns.filter(c => c !== target)" :key="c">{{ c }}</option></select></div>
          <div><label class="label" for="fset">特徵集（選填）</label>
            <select id="fset" v-model="featureSetId" class="field w-full">
              <option value="">（不使用）</option>
              <option v-for="f in featureSets" :key="f.id" :value="f.id">{{ f.name }} v{{ f.version }} · {{ f.output_columns.length }} 個特徵</option></select>
            <p v-if="featureSet" class="mt-1 text-xs text-muted">會在上面的欄位之外，再加上 {{ featureSet.output_columns.length }} 個特徵<template v-if="featureSet.stateful">；會學習參數的特徵只在每個訓練折內計算</template>。
              <RouterLink to="/features" class="text-data hover:underline">管理特徵集</RouterLink></p>
            <p v-else-if="!featureSets.length" class="mt-1 text-xs text-muted">在「<RouterLink to="/features" class="text-data hover:underline">特徵工程</RouterLink>」頁建立後就能在這裡選。</p></div>
          <div><label class="label" for="model">模型</label>
            <select id="model" v-model="modelId" class="field w-full">
              <option v-for="m in taskModels" :key="m.id" :value="m.id" :disabled="!m.available">{{ m.name }}{{ m.available ? '' : `（需安裝 ${m.requires}）` }}</option></select>
            <p v-if="model?.description" class="mt-1 text-xs text-muted">{{ model.description }}</p></div>
          <details class="rounded border border-line p-3" open>
            <summary class="cursor-pointer text-sm">超參數</summary>
            <ParamForm v-if="model" v-model="hp" class="mt-3" :params="model.parameters" />
          </details>
          <details v-if="supervised" class="rounded border border-line p-3">
            <summary class="cursor-pointer text-sm">驗證協定 · {{ SPLITS.find(s => s.id === split.strategy)?.label }}</summary>
            <div class="mt-3 grid grid-cols-2 gap-3">
              <div class="col-span-2"><label class="label" for="sp">切分方式</label>
                <select id="sp" v-model="split.strategy" class="field w-full"><option v-for="s in SPLITS" :key="s.id" :value="s.id">{{ s.label }}</option></select></div>
              <div><label class="label" for="ts">最終測試集比例</label><input id="ts" v-model.number="split.test_size" type="number" step="0.05" min="0" max="0.5" class="field w-full" /></div>
              <div v-if="split.strategy === 'holdout'"><label class="label" for="vs">驗證集比例</label><input id="vs" v-model.number="split.validation_size" type="number" step="0.05" min="0.05" max="0.5" class="field w-full" /></div>
              <div v-else><label class="label" for="k">Folds</label><input id="k" v-model.number="split.n_splits" type="number" min="2" max="20" class="field w-full" /></div>
              <div v-if="split.strategy === 'group_kfold'" class="col-span-2"><label class="label" for="gc">分組欄位</label>
                <select id="gc" v-model="split.group_column" class="field w-full"><option v-for="c in ws.columns" :key="c">{{ c }}</option></select></div>
              <div v-if="split.strategy === 'timeseries'" class="col-span-2"><label class="label" for="tc">時間欄位</label>
                <select id="tc" v-model="split.time_column" class="field w-full"><option v-for="c in ws.columns" :key="c">{{ c }}</option></select></div>
              <p class="col-span-2 text-xs text-muted">最終測試集在調參期間完全不會被使用，只能在實驗完成後評估一次。</p>
            </div>
          </details>
          <div class="grid grid-cols-[1fr_6rem] gap-2">
            <div><label class="label" for="nm">名稱（選填）</label><input id="nm" v-model="name" class="field w-full" /></div>
            <div><label class="label" for="sd">Seed</label><input id="sd" v-model.number="seed" type="number" class="field w-full" /></div>
          </div>
          <div v-if="pre?.issues.length || autoExcluded.length" class="space-y-1.5 rounded border border-line p-2.5 text-xs" aria-live="polite">
            <p class="text-muted">訓練前檢查</p>
            <p v-for="i in pre?.issues ?? []" :key="i.code" class="border-l-2 py-0.5 pl-2" :class="SEV_CLASS[i.severity]">
              <span class="text-fg">{{ i.title }}</span><br /><span class="text-muted">{{ i.detail }}</span>
              <RouterLink v-if="i.action" :to="i.action.page" class="ml-1 text-data hover:underline">前往處理</RouterLink>
            </p>
            <p v-if="autoExcluded.length" class="text-evidence">已自動取消勾選：{{ autoExcluded.join('、') }}（可以在上面手動勾回，勾回時需要確認）</p>
            <label v-if="pre?.blocking" class="flex items-start gap-1.5"><input v-model="ack" type="checkbox" class="mt-0.5" /> 我了解上面的風險，仍要訓練（結果會標註這些問題）</label>
          </div>
          <button class="btn btn-primary w-full justify-center" :disabled="!modelId || !features.length || (supervised && !target) || (pre?.blocking && !ack)">建立並開始訓練</button>
        </form>
        <Notice v-if="formErr" kind="error" class="mt-3">{{ formErr }}</Notice>
      </section>

      <div class="min-w-0 space-y-5">
        <section class="panel p-5">
          <div class="flex flex-wrap items-center gap-3">
            <h2 class="mr-auto">實驗紀錄</h2>
            <button class="btn" :disabled="compareIds.length < 2" @click="compare">比較所選（{{ compareIds.length }}）</button>
          </div>
          <div class="mt-3 overflow-x-auto">
            <table class="w-full text-sm">
              <thead class="text-left text-xs text-muted"><tr><th class="w-8" /><th class="pb-2 font-normal">名稱</th><th class="font-normal">任務</th><th class="font-normal">主要指標</th><th class="text-right font-normal">驗證</th><th class="pl-4 font-normal">狀態</th></tr></thead>
              <tbody>
                <tr v-for="e in experiments" :key="e.id" class="cursor-pointer border-t border-line/50 hover:bg-raised/40" :class="selected?.id === e.id ? 'bg-raised/60' : ''" @click="select(e.id)">
                  <td @click.stop><input v-model="compareIds" type="checkbox" :value="e.id" :aria-label="`比較 ${e.name}`" /></td>
                   <td class="py-1.5">{{ e.name }}<span v-if="e.config.feature_set" class="chip ml-1.5">{{ e.config.feature_set.name }} v{{ e.config.feature_set.version }}</span><span v-if="e.warnings?.length" class="ml-1.5 text-xs text-evidence">{{ e.warnings.length }} 項提醒</span></td>
                  <td class="text-muted">{{ TASKS.find(t => t.id === e.task_type)?.label }}</td>
                  <td class="font-mono text-xs text-muted">{{ e.config.primary_metric }}</td>
                  <td class="num text-right">{{ primary(e) }}</td>
                  <td class="pl-4 text-xs" :class="statusClass(e.status)">{{ e.status }}</td>
                </tr>
                <tr v-if="!experiments.length"><td colspan="6" class="py-4 text-muted">還沒有實驗。左側設定任務、目標與模型後開始訓練。</td></tr>
              </tbody>
            </table>
          </div>
          <Notice v-if="actionErr" kind="error" class="mt-3">{{ actionErr }}</Notice>
        </section>

        <section v-if="comparison" class="panel p-5">
          <div class="flex items-baseline justify-between gap-2"><h2 class="mr-auto">實驗比較</h2><AddToCase source-type="chart" :source-id="comparison.chart?.id" default-title="實驗比較" /><button class="text-xs text-muted hover:text-fg" @click="comparison = null">關閉</button></div>
          <Notice v-if="!comparison.comparable" kind="warning" class="mt-3">{{ comparison.note }}</Notice>
          <p v-else class="mt-2 text-sm text-muted">相同資料版本、目標與驗證協定，可直接比較。主要指標 <span class="font-mono">{{ comparison.primary_metric }}</span>（{{ comparison.lower_is_better ? '越低越好' : '越高越好' }}）。<span v-if="comparison.differences.length">差異：{{ comparison.differences.join('、') }}</span></p>
          <table class="mt-3 w-full text-sm">
            <tbody><tr v-for="r in comparison.rows" :key="r.id" class="border-t border-line/50" :class="r.id === comparison.best_experiment_id ? 'text-evidence' : ''">
              <td class="py-1.5">{{ r.name }}<span v-if="r.feature_set" class="chip ml-1.5">{{ r.feature_set }}</span><span v-if="r.id === comparison.best_experiment_id" class="ml-2 text-xs">最佳</span></td><td class="font-mono text-xs">{{ r.model_id }}</td>
              <td class="num text-right">{{ typeof r.primary_metric_value === 'number' ? r.primary_metric_value.toFixed(4) : '—' }}</td></tr></tbody>
          </table>
          <PlotChart class="mt-3" :spec="comparison.chart.spec" />
        </section>

        <section v-if="selected" id="exp-detail" class="panel p-5">
          <div class="flex flex-wrap items-center gap-2">
            <h2 class="mr-auto">{{ selected.name }} <span class="ml-1 text-sm font-normal" :class="statusClass(selected.status)">{{ selected.status }}</span></h2>
            <AddToCase v-if="selected.status === 'completed'" source-type="experiment" :source-id="selected.id" :default-title="`實驗 ${selected.name}`" />
            <button v-if="['queued', 'running'].includes(selected.status)" class="btn btn-danger" @click="cancel(selected)">取消訓練</button>
            <template v-if="selected.status === 'completed'">
              <button class="btn" @click="cloneWith(selected)">換模型再跑一次</button>
              <button class="btn" title="請 ML 教練診斷這個實驗" @click="dock.ask(`實驗「${selected.name}」為什麼表現這樣？怎麼改善？`, { agent: 'ml', experiment_id: selected.id })">🎓 問 ML 教練</button>
              <button v-if="['classification', 'regression'].includes(selected.task_type) && !selected.repro?.test_evaluated_at && selected.metrics?.data_summary?.test_rows_reserved"
                      class="btn" @click="finalTest(selected)">評估最終測試集</button>
            </template>
          </div>
          <div v-if="selected.job && ['queued', 'running'].includes(selected.status)" class="mt-3">
            <div class="h-1.5 overflow-hidden rounded bg-ink" role="progressbar" :aria-valuenow="Math.round(selected.job.progress * 100)" aria-valuemin="0" aria-valuemax="100">
              <div class="h-full bg-evidence transition-all" :style="{ width: `${selected.job.progress * 100}%` }" />
            </div>
            <p class="mt-1 text-xs text-muted">{{ selected.job.logs.at(-1)?.msg }}</p>
          </div>
          <Notice v-if="selected.status === 'failed'" kind="error" class="mt-3" title="訓練失敗">{{ selected.job?.error }}</Notice>

          <ul v-if="selected.warnings?.length" class="mt-4 space-y-1.5">
            <li v-for="w in selected.warnings" :key="w.code + w.message" class="border-l-2 py-0.5 pl-3 text-sm" :class="w.severity === 'error' ? 'border-danger' : w.severity === 'warning' ? 'border-evidence' : 'border-line'">
              <span class="mr-2 font-mono text-xs text-muted">{{ w.code }}</span>{{ w.message }}
            </li>
          </ul>

          <template v-if="selected.status === 'completed'">
            <div class="mt-5 overflow-x-auto"><table v-if="metricRows.length" class="w-full max-w-3xl text-sm">
              <thead class="text-left text-xs text-muted"><tr><th class="pb-1 pr-3 font-normal">指標</th><th class="px-3 text-right font-normal">驗證</th><th class="px-3 text-right font-normal">± 標準差</th><th class="px-3 text-right font-normal">訓練</th><th class="px-3 text-right font-normal">基準</th><th class="pl-3 text-right font-normal">最終測試</th></tr></thead>
              <tbody><tr v-for="r in metricRows" :key="r.k" class="border-t border-line/50" :class="r.k === selected.config.primary_metric ? 'text-evidence' : ''">
                <td class="py-1 pr-3 font-mono text-[12.5px]">{{ r.k }}</td><td class="num px-3 text-right">{{ f(r.v) }}</td><td class="num px-3 text-right text-muted">{{ f(r.sd) }}</td>
                <td class="num px-3 text-right text-muted">{{ f(r.tr) }}</td><td class="num px-3 text-right text-muted">{{ f(r.base) }}</td><td class="num pl-3 text-right">{{ f(r.test) }}</td></tr></tbody>
            </table></div>
            <ul v-if="selected.metrics.notes?.length" class="mt-3 list-disc pl-5 text-xs text-muted"><li v-for="n in selected.metrics.notes" :key="n">{{ n }}</li></ul>

            <div v-if="selected.metrics.unsupervised?.top_anomalies" class="mt-5">
              <h3>最不尋常的紀錄</h3>
              <div class="mt-2 max-h-72 overflow-auto rounded border border-line">
                <table class="w-full text-xs"><thead class="sticky top-0 bg-raised text-left"><tr><th v-for="k in Object.keys(selected.metrics.unsupervised.top_anomalies[0] ?? {})" :key="k" class="px-2 py-1.5 font-medium">{{ k }}</th></tr></thead>
                  <tbody><tr v-for="(r, i) in selected.metrics.unsupervised.top_anomalies" :key="i" class="border-t border-line/50"><td v-for="(v, k) in r" :key="k" class="px-2 py-1 font-mono">{{ v }}</td></tr></tbody></table>
              </div>
            </div>

            <div v-if="anyOutliers" class="mt-5 flex flex-wrap items-center gap-2 text-xs" role="group" aria-label="圖表顯示範圍">
              <span class="text-muted">有極端值，圖表顯示範圍：</span>
              <button v-for="m in ([['p99', '1–99 百分位'], ['all', '全部'], ['log', '對數座標']] as const)" :key="m[0]" class="chip"
                      :class="rangeMode === m[0] ? '!border-evidence text-evidence' : 'hover:border-muted'" :aria-pressed="rangeMode === m[0]" @click="rangeMode = m[0]">{{ m[1] }}</button>
            </div>
            <div class="mt-3 grid gap-4 2xl:grid-cols-2">
              <div v-for="c in shownCharts" :key="c.id" class="rounded border border-line/60 p-2"><PlotChart :spec="c.spec" :height="300" /></div>
            </div>

            <details class="mt-5 text-sm">
              <summary class="cursor-pointer text-muted">可重現資訊</summary>
              <pre class="mt-2 overflow-auto rounded bg-ink p-3 font-mono text-[11.5px] text-fg/80">{{ JSON.stringify(selected.repro, null, 2) }}</pre>
            </details>
            <ExplainPanel v-if="selected.status === 'completed' && ['classification', 'regression'].includes(selected.task_type)" :experiment-id="selected.id" />
          </template>
        </section>
        <AutoMLPanel :models="models" @promoted="id => { loadExperiments(); select(id) }" />
      </div>
    </div>
  </NeedDataset>
</template>
