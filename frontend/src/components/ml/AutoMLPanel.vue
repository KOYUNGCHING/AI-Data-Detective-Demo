<script setup lang="ts">
// Phase 3 — reviewable AutoML: plan → approve → run (background job) → trials → promote → one-time final test.
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import { useInvestigation } from '@/stores/investigation'
import type { ModelInfo } from '@/types'
import Notice from '@/components/common/Notice.vue'

const emit = defineEmits<{ promoted: [experimentId: string] }>()
const props = defineProps<{ models: ModelInfo[] }>()
const ws = useWorkspace()
const inv = useInvestigation()
const task = ref<'classification' | 'regression'>('regression')
const target = ref('')
const budget = ref<'quick' | 'standard' | 'full'>('quick')
const sampler = ref<'tpe' | 'random' | 'grid'>('tpe')
const picked = ref<string[]>([])
const seed = ref(42)
const plan = ref<Record<string, any> | null>(null)
const spaces = ref('')
const studies = ref<Record<string, any>[]>([])
const study = ref<Record<string, any> | null>(null)
const caps = ref<Record<string, any>>({})
const err = ref<string | null>(null)
let timer: number | undefined

const taskModels = computed(() => props.models.filter(m => m.task_type === task.value && m.available))
onMounted(async () => { caps.value = await api.get('/automl/capabilities'); if (!caps.value.optuna) sampler.value = 'random'; await load() })
onBeforeUnmount(() => clearInterval(timer))
watch(() => ws.datasetId, load)
watch(() => inv.current?.target_column, t => { if (t && !target.value) target.value = t }, { immediate: true })
// the task follows the target: a numeric target is regression, anything else classification (you can still switch)
watch(target, t => {
  const dtype = ws.version?.schema.find(c => c.name === t)?.dtype ?? ''
  if (t) task.value = /int|float|double|decimal|number/i.test(dtype) && !/bool/i.test(dtype) ? 'regression' : 'classification'
}, { immediate: true })
watch(task, () => { picked.value = picked.value.filter(id => taskModels.value.some(m => m.id === id)) })

// R-14: candidate models as tick boxes grouped by family, instead of a Cmd-click multi-select
const FAMILY: Record<string, string> = { logistic_regression: '線性', linear_regression: '線性', ridge: '線性', lasso: '線性',
  decision_tree_clf: '樹模型', random_forest_clf: '樹模型', random_forest_reg: '樹模型', gradient_boosting_clf: '樹模型', gradient_boosting_reg: '樹模型',
  xgboost_clf: '樹模型', xgboost_reg: '樹模型' }
const groups = computed(() => {
  const g: Record<string, ModelInfo[]> = {}
  for (const m of taskModels.value) (g[FAMILY[m.id] ?? '其他'] ??= []).push(m)
  return Object.entries(g)
})
const toggle = (id: string) => { picked.value = picked.value.includes(id) ? picked.value.filter(x => x !== id) : [...picked.value, id] }

// R-10: the same pre-training check as the experiment form, shown in the plan review
const preIssues = ref<{ code: string; severity: string; title: string; detail: string; action?: { page: string } }[]>([])

const STATUS: Record<string, string> = { completed: '完成', pruned: '剪枝', failed: '失敗', running: '執行中', queued: '排隊中' }
function paramText(p: Record<string, unknown> | null | undefined): string {
  if (!p || !Object.keys(p).length) return '（預設）'
  return Object.entries(p).map(([k, v]) => `${k}=${typeof v === 'number' && !Number.isInteger(v) ? Number(v.toPrecision(4)) : v}`).join(', ')
}

async function load() {
  if (!ws.datasetId) return
  studies.value = await api.get('/automl/studies', { dataset_id: ws.datasetId })
  if (study.value) await open(study.value.id)
}
async function open(id: string) {
  study.value = await api.get(`/automl/studies/${id}`)
  clearInterval(timer)
  if (study.value?.status === 'running') timer = window.setInterval(() => open(id), 1500)
  // keep the dropdown label in step with the study (R-09: it kept saying "running")
  const i = studies.value.findIndex(x => x.id === id)
  if (i >= 0 && study.value && studies.value[i].status !== study.value.status) studies.value[i] = { ...studies.value[i], status: study.value.status }
}
async function makePlan() {
  err.value = null; plan.value = null
  try {
    plan.value = await api.post('/automl/studies/plan', { dataset_id: ws.datasetId, version_id: ws.versionId, task_type: task.value, target: target.value,
      models: picked.value.length ? picked.value : null, budget: budget.value, sampler: sampler.value, seed: seed.value })
    spaces.value = JSON.stringify(plan.value!.search_spaces, null, 2)
    try {
      const pf = await api.post<{ issues: typeof preIssues.value }>('/experiments/preflight', { dataset_id: ws.datasetId, version_id: ws.versionId,
        task_type: task.value, target: target.value, features: plan.value!.features, case_id: inv.caseId ?? null })
      preIssues.value = pf.issues.filter(i => i.code !== 'LEAKAGE_SUSPECT') // leakage columns are already excluded from the plan
    } catch { preIssues.value = [] }
  } catch (e) { err.value = (e as Error).message }
}
async function approve() {
  if (!plan.value) return
  try {
    const st = await api.post<Record<string, any>>('/automl/studies', { ...plan.value, search_spaces: JSON.parse(spaces.value) })
    await api.post(`/automl/studies/${st.id}/run`)
    plan.value = null
    await load(); await open(st.id)
  } catch (e) { err.value = (e as Error).message }
}
async function act(path: string, body: unknown = {}) {
  if (!study.value) return
  err.value = null
  try {
    const r = await api.post<Record<string, any>>(`/automl/studies/${study.value.id}/${path}`, body)
    if (path === 'promote' && r.experiment) emit('promoted', r.experiment.id)
    await open(study.value.id); await load()
  } catch (e) { err.value = (e as Error).message }
}
function finalTest() {
  if (!confirm('最終測試集只能評估一次，評估後這個 study 會關閉，之後的調參需要新的 study。確定？')) return
  act('final-test', { approve: true })
}
const fmt = (v: unknown) => typeof v === 'number' ? Number(v.toPrecision(5)).toLocaleString() : v ?? '—'
const best = computed(() => study.value?.trials?.find((t: any) => t.id === study.value?.best_trial_id))
</script>

<template>
  <section class="panel space-y-4 p-5">
    <div class="flex flex-wrap items-baseline gap-2"><h2 class="mr-auto">AutoML 超參數搜尋</h2>
      <span class="text-xs text-muted">先產生可審核的計畫 → 核准後在背景執行；最終測試集全程封存</span></div>
    <Notice v-if="err" kind="error">{{ err }}</Notice>
    <div class="grid gap-3 md:grid-cols-6">
      <div><label class="label" for="am-task">任務</label><select id="am-task" v-model="task" class="field w-full"><option value="regression">迴歸</option><option value="classification">分類</option></select></div>
      <div><label class="label" for="am-tgt">目標</label><select id="am-tgt" v-model="target" class="field w-full"><option value="" disabled>選擇</option><option v-for="c in ws.columns" :key="c">{{ c }}</option></select></div>
      <div><label class="label" for="am-b">預算</label><select id="am-b" v-model="budget" class="field w-full">
        <option v-for="(b, k) in caps.budgets ?? {}" :key="k" :value="k">{{ ({ quick: '快速', standard: '標準', full: '完整' } as any)[k] }}（{{ b.n_trials }} 次／{{ b.timeout_s / 60 }} 分）</option></select></div>
      <div><label class="label" for="am-s">搜尋方法</label><select id="am-s" v-model="sampler" class="field w-full"><option value="tpe" :disabled="!caps.optuna">Optuna TPE</option><option value="random">Random</option><option value="grid">Grid</option></select></div>
      <div><label class="label" for="am-seed">seed</label><input id="am-seed" v-model.number="seed" type="number" class="field w-full" /></div>
      <div class="flex items-end"><button class="btn btn-primary w-full justify-center" :disabled="!target" @click="makePlan">產生計畫</button></div>
      <fieldset class="md:col-span-6">
        <legend class="label flex items-center gap-2">候選模型（不選＝全部 {{ taskModels.length }} 個可用模型）
          <span class="text-fg/80">已選 {{ picked.length || '全部' }}</span>
          <button type="button" class="text-data hover:underline" @click="picked = taskModels.map(m => m.id)">全選</button>
          <button type="button" class="text-data hover:underline" @click="picked = []">清除</button></legend>
        <div class="mt-1 space-y-1.5">
          <div v-for="[fam, ms] in groups" :key="fam" class="flex flex-wrap items-center gap-1.5 text-xs">
            <span class="w-12 shrink-0 text-muted">{{ fam }}</span>
            <label v-for="m in ms" :key="m.id" class="chip cursor-pointer select-none" :class="picked.includes(m.id) ? '!border-evidence text-evidence' : 'hover:border-muted'">
              <input type="checkbox" class="sr-only" :checked="picked.includes(m.id)" @change="toggle(m.id)" />{{ picked.includes(m.id) ? '✓ ' : '' }}{{ m.name }}</label>
          </div>
        </div>
      </fieldset>
    </div>

    <div v-if="plan" class="rounded border border-evidence/40 p-4 text-sm">
      <h3>請審核計畫</h3>
      <dl class="mt-2 grid gap-x-4 gap-y-1 md:grid-cols-[8rem_1fr]">
        <dt class="text-muted">資料版本</dt><dd class="font-mono text-xs">{{ plan.dataset_version_id }}</dd>
        <dt class="text-muted">特徵（{{ plan.features.length }}）</dt><dd class="text-xs">{{ plan.features.join('、') }}</dd>
        <template v-if="plan.excluded_features?.length"><dt class="text-muted">已排除</dt><dd class="text-xs text-evidence">{{ plan.excluded_features.map((x: any) => `${x.column}（${x.reason}）`).join('、') }}</dd></template>
        <template v-if="preIssues.length"><dt class="text-muted">訓練前檢查</dt>
          <dd class="space-y-1 text-xs"><p v-for="i in preIssues" :key="i.code" :class="i.severity === 'error' ? 'text-danger' : 'text-evidence'">{{ i.title }}
            <RouterLink v-if="i.action" :to="i.action.page" class="ml-1 text-data hover:underline">前往處理</RouterLink></p></dd></template>
        <dt class="text-muted">切分</dt><dd>{{ plan.split.strategy }}，{{ plan.split.n_splits }} 折；最終測試集 {{ (plan.split.test_size * 100).toFixed(0) }}%（封存）</dd>
        <dt class="text-muted">主要指標</dt><dd>{{ plan.metric }}（{{ plan.direction === 'minimize' ? '越低越好' : '越高越好' }}）</dd>
        <dt class="text-muted">預算</dt><dd>{{ plan.budget.n_trials }} 次試驗、最多 {{ plan.budget.timeout_s }} 秒、約 {{ plan.estimated_fits }} 次擬合；{{ plan.sampler }}<span v-if="plan.pruner">，pruning：{{ plan.pruner }}</span></dd>
        <dt class="text-muted">測試集政策</dt><dd class="text-xs">{{ plan.test_policy }}</dd>
      </dl>
      <label class="label mt-3" for="am-sp">搜尋空間（可以縮小範圍；不在原本 schema 內的參數會被忽略）</label>
      <textarea id="am-sp" v-model="spaces" rows="8" class="field w-full font-mono text-xs" />
      <div class="mt-2 flex gap-2"><button class="btn btn-primary" @click="approve">核准並執行</button><button class="btn" @click="plan = null">取消</button></div>
    </div>

    <div v-if="studies.length" class="flex flex-wrap items-center gap-2 text-sm">
      <label class="text-xs text-muted" for="am-st">Study</label>
      <select id="am-st" class="field w-80" :value="study?.id ?? ''" @change="open(($event.target as HTMLSelectElement).value)">
        <option value="" disabled>選擇</option><option v-for="s in studies" :key="s.id" :value="s.id">{{ s.name }}（{{ s.status }}）</option></select>
    </div>
    <div v-if="study" class="space-y-3">
      <div class="flex flex-wrap items-center gap-2 text-sm">
        <span class="chip">{{ study.status }}</span>
        <span>{{ study.summary.completed ?? 0 }} 完成／{{ study.summary.failed ?? 0 }} 失敗／{{ study.summary.pruned ?? 0 }} 剪枝</span>
        <span v-if="best" class="text-evidence">最佳：{{ best.model_id }} {{ study.plan.metric }} = {{ fmt(best.value) }} ± {{ fmt(best.value_std) }}</span>
        <span class="ml-auto flex gap-2">
          <button v-if="study.status === 'running'" class="btn btn-danger !py-0.5 text-xs" @click="act('cancel')">取消</button>
          <button v-if="['completed', 'cancelled'].includes(study.status) && study.best_trial_id && !study.promoted_experiment_id" class="btn !py-0.5 text-xs" @click="act('promote')">把最佳試驗建立成實驗</button>
          <button v-if="study.promoted_experiment_id && study.status !== 'closed'" class="btn btn-primary !py-0.5 text-xs" @click="finalTest">最終測試（一次）</button>
        </span>
      </div>
      <p class="text-xs text-muted">{{ study.summary.note }}<span v-if="study.summary.final_test"> · 最終測試：{{ fmt(study.summary.final_test[study.plan.metric]) }}</span></p>
      <div class="max-h-80 overflow-auto rounded border border-line">
        <table class="w-full table-fixed text-xs">
          <colgroup><col class="w-10" /><col class="w-40" /><col /><col class="w-28" /><col class="w-24" /><col class="w-16" /><col class="w-16" /></colgroup>
          <thead class="sticky top-0 z-10 bg-raised text-left text-muted">
            <tr><th class="px-2 py-1.5 font-medium">#</th><th class="px-2 font-medium">模型</th><th class="px-2 font-medium">參數</th>
              <th class="px-2 text-right font-medium">驗證 {{ study.plan.metric }}</th><th class="px-2 text-right font-medium">± 標準差</th>
              <th class="px-2 font-medium">狀態</th><th class="px-2 text-right font-medium">耗時 秒</th></tr>
          </thead>
          <tbody><tr v-for="t in study.trials" :key="t.id" class="border-t border-line/60" :class="t.id === study.best_trial_id ? 'bg-evidence-soft text-evidence' : ''">
            <td class="num px-2 py-1">{{ t.number }}<span v-if="t.id === study.best_trial_id" title="最佳試驗"> ★</span></td>
            <td class="truncate px-2" :title="t.model_id">{{ t.model_id }}</td>
            <td class="truncate px-2 font-mono" :title="JSON.stringify(t.params)">{{ paramText(t.params) }}</td>
            <td class="num px-2 text-right">{{ t.value === null || t.value === undefined ? '—' : fmt(t.value) }}</td>
            <td class="num px-2 text-right text-muted">{{ t.value_std === null || t.value_std === undefined ? '—' : fmt(t.value_std) }}</td>
            <td class="px-2" :class="t.status === 'failed' ? 'text-danger' : t.status === 'pruned' ? 'text-muted' : ''" :title="t.failure_reason ?? ''">{{ STATUS[t.status] ?? t.status }}</td>
            <td class="num px-2 text-right text-muted">{{ Number(t.duration_s ?? 0).toFixed(1) }}</td></tr></tbody>
        </table>
      </div>
      <p class="text-xs text-muted">「剪枝」代表前幾折分數明顯落後，提早停止以節省時間；參數顯示 4 位有效數字，滑鼠移上去看完整值。</p>
    </div>
  </section>
</template>
