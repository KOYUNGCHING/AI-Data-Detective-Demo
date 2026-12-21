<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import type { ChartArtifact } from '@/types'
import NeedDataset from '@/components/common/NeedDataset.vue'
import Notice from '@/components/common/Notice.vue'
import PlotChart from '@/components/charts/PlotChart.vue'
import AddToCase from '@/components/case/AddToCase.vue'

interface EdaResult {
  id: string
  dataset_version_id: string
  row_count: number
  sampled: boolean
  notes: string[]
  correlations: { top_pairs?: { a: string; b: string; pearson: number; spearman: number }[]; method_note?: string }
  bivariate: Record<string, any>[]
  charts: ChartArtifact[]
}

const ws = useWorkspace()
const target = ref('')
const maxCharts = ref(16)
const result = ref<EdaResult | null>(null)
const busy = ref(false)
const err = ref<string | null>(null)
watch(() => ws.versionId, (v, old) => { if (old) result.value = null })
const route = useRoute()
onMounted(async () => { // deep link from the evidence board: /eda?run=an_…
  if (typeof route.query.run === 'string') {
    try { result.value = await api.get<EdaResult>(`/analysis-runs/${route.query.run}`) } catch (e) { err.value = (e as Error).message }
  }
})

async function run() {
  busy.value = true; err.value = null
  try {
    result.value = await api.post<EdaResult>('/eda/runs', { dataset_id: ws.datasetId, version_id: ws.versionId, target: target.value || null, max_charts: maxCharts.value })
  } catch (e) { err.value = (e as Error).message } finally { busy.value = false }
}
const caption = (c: ChartArtifact) => `來源：Auto EDA ${c.source_artifact_id} · 版本 v${ws.versions.find(v => v.id === c.dataset_version_id)?.version_number ?? '?'} · ${new Date(c.created_at).toLocaleString('zh-TW', { hour12: false })}`
</script>

<template>
  <NeedDataset>
    <div class="mx-auto max-w-7xl space-y-5">
      <section class="panel flex flex-wrap items-end gap-4 p-5">
        <div><label class="label" for="tgt">目標欄位（選填，用於雙變量分析）</label>
          <select id="tgt" v-model="target" class="field w-56"><option value="">（不指定）</option><option v-for="c in ws.columns" :key="c">{{ c }}</option></select></div>
        <div><label class="label" for="mc">圖表上限</label><input id="mc" v-model.number="maxCharts" type="number" min="1" max="40" class="field w-24" /></div>
        <button class="btn btn-primary" :disabled="busy" @click="run">{{ busy ? '分析中…' : '執行 Auto EDA' }}</button>
        <p class="basis-full text-xs text-muted">大型資料會自動抽樣；identifier、自由文字與常數欄位不會出現在分布與相關分析中。</p>
      </section>
      <Notice v-if="err" kind="error">{{ err }}</Notice>

      <template v-if="result">
        <div class="flex items-center justify-end gap-2 text-xs text-muted">EDA 執行 {{ result.id }}<AddToCase source-type="analysis_run" :source-id="result.id" label="整份 EDA" /></div>
        <Notice v-for="n in result.notes" :key="n">{{ n }}</Notice>
        <section v-if="result.correlations.top_pairs?.length" class="panel p-5">
          <h2>相關性最高的數值欄位組合</h2>
          <p class="mt-1 text-xs text-muted">{{ result.correlations.method_note }}</p>
          <table class="mt-3 w-full max-w-2xl text-sm">
            <thead class="text-left text-xs text-muted"><tr><th class="pb-1 font-normal">欄位 A</th><th class="font-normal">欄位 B</th><th class="text-right font-normal">Pearson r</th><th class="text-right font-normal">Spearman ρ</th></tr></thead>
            <tbody>
              <tr v-for="p in result.correlations.top_pairs.slice(0, 8)" :key="p.a + p.b" class="border-t border-line/50">
                <td class="py-1 font-mono text-[12.5px]">{{ p.a }}</td><td class="font-mono text-[12.5px]">{{ p.b }}</td>
                <td class="num text-right" :class="Math.abs(p.pearson) > 0.7 ? 'text-evidence' : ''">{{ p.pearson?.toFixed(3) }}</td>
                <td class="num text-right">{{ p.spearman?.toFixed(3) }}</td>
              </tr>
            </tbody>
          </table>
        </section>
        <div class="grid gap-5 lg:grid-cols-2">
          <section v-for="c in result.charts" :key="c.id" class="panel p-3">
            <div class="mb-1 flex justify-end"><AddToCase source-type="chart" :source-id="c.id" :default-title="c.title" /></div>
            <PlotChart :spec="c.spec" :caption="caption(c)" />
          </section>
        </div>
      </template>
    </div>
  </NeedDataset>
</template>
