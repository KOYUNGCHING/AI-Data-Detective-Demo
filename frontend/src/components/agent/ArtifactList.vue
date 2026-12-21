<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '@/services/api'
import type { ChartArtifact } from '@/types'
import type { Artifact } from '@/composables/useAgentRun'
import DataTable from '@/components/common/DataTable.vue'
import PlotChart from '@/components/charts/PlotChart.vue'
import DiagnosisCard from '@/components/agent/DiagnosisCard.vue'

const props = defineProps<{ artifacts: Artifact[] }>()
const charts = ref<Record<string, ChartArtifact>>({})
const showAll = ref(false)

const chartIds = computed(() => [...new Set(props.artifacts.filter(a => a.type === 'chart').map(a => a.chart_id as string))])
const visibleCharts = computed(() => (showAll.value ? chartIds.value : chartIds.value.slice(0, 4)))
const tables = computed(() => props.artifacts.filter(a => a.type === 'table' && Array.isArray(a.columns) && Array.isArray(a.rows)))
const experiments = computed(() => props.artifacts.filter(a => a.type === 'experiment'))
const versions = computed(() => props.artifacts.filter(a => a.type === 'version'))
const stats = computed(() => props.artifacts.filter(a => a.type === 'stat' && a.result))
const proposals = computed(() => props.artifacts.filter(a => a.type === 'feature_proposals' && Array.isArray(a.proposals)))
const featureSets = computed(() => props.artifacts.filter(a => a.type === 'feature_set'))
const diagnoses = computed(() => props.artifacts.filter(a => a.type === 'diagnosis' && Array.isArray(a.findings)))
const automlPlans = computed(() => props.artifacts.filter(a => a.type === 'automl_plan' && a.plan))

async function load() {
  for (const id of visibleCharts.value) {
    if (charts.value[id]) continue
    try { charts.value[id] = await api.get<ChartArtifact>(`/charts/${id}`) } catch { /* chart deleted */ }
  }
}
onMounted(load)
watch(visibleCharts, load)
const fmt = (v: unknown) => (typeof v === 'number' ? (Math.abs(v) < 1e-3 && v !== 0 ? v.toExponential(2) : Number(v.toPrecision(4)).toString()) : String(v ?? '—'))
</script>

<template>
  <div v-if="artifacts.length" class="mt-3 space-y-3">
    <div v-for="v in versions" :key="v.version_id" class="rounded border border-ok/40 bg-ok/10 px-3 py-2 text-sm text-ok">
      已建立資料版本 v{{ v.version_number }}，並設為使用中版本。
    </div>
    <div v-for="f in featureSets" :key="f.feature_set_id" class="flex flex-wrap items-center gap-3 rounded border border-ok/40 bg-ok/10 px-3 py-2 text-sm">
      <span>已建立特徵集 <span class="font-medium">{{ f.name }} v{{ f.version }}</span>（{{ f.output_columns?.length ?? 0 }} 個特徵）</span>
      <RouterLink :to="{ path: '/ml', query: { feature_set: f.feature_set_id } }" class="ml-auto text-xs text-data hover:underline">用來訓練</RouterLink>
      <RouterLink to="/features" class="text-xs text-data hover:underline">在特徵工程頁查看</RouterLink>
    </div>
    <div v-for="(p, i) in proposals" :key="'fp' + i" class="rounded border border-line px-3 py-2 text-sm">
      <p class="font-medium">候選特徵<span v-if="p.target" class="text-muted">（目標 {{ p.target }}）</span></p>
      <ul class="mt-1.5 space-y-1">
        <li v-for="x in p.proposals" :key="x.name" class="text-xs">
          <span class="font-mono">{{ x.name }}</span>
          <span v-if="x.leakage_risk !== 'low'" class="ml-1 text-evidence">洩漏風險中</span>
          <span v-if="typeof x.score === 'number'" class="num ml-1 text-muted">MI {{ x.score.toFixed(3) }}</span>
          <span class="block text-muted">{{ x.rationale }}</span>
        </li>
      </ul>
    </div>
    <div v-for="e in experiments" :key="e.experiment_id" class="flex flex-wrap items-center gap-3 rounded border border-line px-3 py-2 text-sm">
      <span class="font-medium">{{ e.name }}</span>
      <span class="font-mono text-xs text-muted">{{ e.experiment_id }}</span>
      <span class="text-xs" :class="e.status === 'completed' ? 'text-ok' : 'text-danger'">{{ e.status }}</span>
      <RouterLink to="/ml" class="ml-auto text-xs text-data hover:underline">在機器學習頁查看</RouterLink>
    </div>
    <div v-for="s in stats" :key="s.analysis_id" class="rounded border border-line px-3 py-2 text-sm">
      <p class="font-medium">{{ s.result.method }}</p>
      <p class="num mt-1 text-xs text-muted">
        統計量 {{ fmt(typeof s.result.test_statistic === 'object' ? Object.values(s.result.test_statistic ?? {})[0] : s.result.test_statistic) }} ·
        p {{ fmt(s.result.p_value) }}<template v-if="s.result.effect_size"> · {{ s.result.effect_size.name }} {{ fmt(s.result.effect_size.value) }}</template>
      </p>
    </div>
    <div v-for="t in tables" :key="t.result_id">
      <p class="mb-1 font-mono text-[11.5px] text-muted">{{ t.query }}</p>
      <DataTable :columns="t.columns.map((c: any) => ({ name: c.name, dtype: c.type }))" :rows="t.rows" max-height="260px" />
      <p v-if="t.row_count > t.rows.length" class="mt-1 text-xs text-muted">只顯示前 {{ t.rows.length }} 列（共 {{ t.row_count }} 列）</p>
    </div>
    <div v-if="chartIds.length" class="grid gap-3 lg:grid-cols-2">
      <div v-for="id in visibleCharts" :key="id" class="rounded border border-line/70 p-1.5">
        <PlotChart v-if="charts[id]" :spec="charts[id].spec" :height="250" />
        <div v-else class="flex h-[250px] items-center justify-center text-xs text-muted">載入圖表…</div>
      </div>
    </div>
    <button v-if="chartIds.length > 4 && !showAll" class="text-xs text-data hover:underline" @click="showAll = true">顯示全部 {{ chartIds.length }} 張圖</button>
    <DiagnosisCard v-for="d in diagnoses" :key="d.experiment_id" :experiment-id="d.experiment_id" :findings="d.findings" />
    <div v-for="p in automlPlans" :key="p.experiment_id + (p.plan.name ?? '')" class="rounded border border-line px-3 py-2 text-xs">
      <p class="font-medium text-fg">AutoML 計畫（尚未執行）：{{ p.plan.name }}</p>
      <p class="mt-0.5 text-muted">預算 {{ p.plan.budget?.preset ?? p.plan.budget }} · 搜尋 {{ p.plan.sampler }} · 指標 {{ p.plan.metric }}</p>
      <RouterLink to="/ml" class="mt-1 inline-block text-data hover:underline">到機器學習頁檢查並執行</RouterLink>
    </div>
  </div>
</template>
