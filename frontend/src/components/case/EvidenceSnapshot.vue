<script setup lang="ts">
// Read-only rendering of an evidence snapshot (what was captured when it was added).
import { computed } from 'vue'
import PlotChart from '@/components/charts/PlotChart.vue'
import type { PlotSpec } from '@/types'

const props = defineProps<{ snapshot: Record<string, any>; compact?: boolean }>()
const s = computed(() => props.snapshot)
const fmt = (v: unknown): string => {
  if (typeof v === 'number') return Math.abs(v) < 1e-3 && v !== 0 ? v.toExponential(2) : Number(v.toPrecision(5)).toLocaleString()
  if (v === null || v === undefined) return '—'
  if (typeof v === 'object') return Object.entries(v as Record<string, unknown>).filter(([, x]) => typeof x !== 'object').map(([k, x]) => `${k}=${fmt(x)}`).join('；')
  return String(v)
}
</script>

<template>
  <div class="text-sm">
    <template v-if="s.kind === 'chart'">
      <PlotChart v-if="s.spec" :spec="s.spec as PlotSpec" :height="compact ? 220 : 300" />
      <p v-else class="text-muted">（圖表太大，只保留標題）</p>
    </template>
    <dl v-else-if="s.kind === 'statistics'" class="grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-4">
      <div><dt class="text-xs text-muted">方法</dt><dd>{{ s.method }}</dd></div>
      <div><dt class="text-xs text-muted">p 值</dt><dd class="num">{{ fmt(s.p_value) }}</dd></div>
      <div><dt class="text-xs text-muted">效果量</dt><dd class="num">{{ s.effect_size ? `${s.effect_size.name} ${fmt(s.effect_size.value)}` : '—' }}</dd></div>
      <div><dt class="text-xs text-muted">樣本數</dt><dd class="num">{{ fmt(s.sample_size) }}</dd></div>
      <p v-if="!compact && s.interpretation" class="col-span-full mt-1 text-fg/85">{{ s.interpretation }}</p>
      <p v-if="(s.assumptions ?? []).some((a: any) => a.passed === false)" class="col-span-full text-xs text-evidence">⚠ 有假設未通過：{{ s.assumptions.filter((a: any) => a.passed === false).map((a: any) => a.name).join('、') }}</p>
    </dl>
    <div v-else-if="s.kind === 'experiment'">
      <p class="text-xs text-muted">{{ s.model_id }} · 目標 {{ s.target ?? '—' }} · 主要指標 {{ s.primary_metric }}</p>
      <table class="mt-1 text-xs"><tbody>
        <tr v-for="(v, k) in Object.fromEntries(Object.entries(s.validation ?? {}).filter(([, x]) => typeof x === 'number').slice(0, compact ? 3 : 8))" :key="k">
          <td class="pr-3 font-mono">{{ k }}</td><td class="num">{{ fmt(v) }}</td><td class="pl-3 text-muted">基準 {{ fmt(s.baseline?.[k]) }}</td><td v-if="s.test" class="pl-3 text-muted">測試 {{ fmt(s.test?.[k]) }}</td>
        </tr></tbody></table>
    </div>
    <div v-else-if="s.kind === 'sql'">
      <pre class="max-h-24 overflow-auto rounded bg-ink p-2 font-mono text-[11.5px]">{{ s.sql }}</pre>
      <div v-if="s.result" class="mt-1 max-h-48 overflow-auto"><table class="text-xs"><thead><tr><th v-for="c in s.result.columns" :key="c" class="pr-3 text-left font-normal text-muted">{{ c }}</th></tr></thead>
        <tbody><tr v-for="(r, i) in s.result.rows.slice(0, compact ? 5 : 20)" :key="i"><td v-for="(x, j) in r" :key="j" class="num pr-3">{{ fmt(x) }}</td></tr></tbody></table></div>
    </div>
    <pre v-else-if="s.kind === 'python'" class="max-h-40 overflow-auto rounded bg-ink p-2 font-mono text-[11.5px]">{{ s.stdout || s.error || '（沒有文字輸出）' }}</pre>
    <div v-else-if="s.kind === 'profile'"><p>{{ s.rows }} 列 × {{ s.columns }} 欄 · 缺值 {{ (s.missing_rate * 100).toFixed(1) }}% · 重複列 {{ s.duplicate_rows }} · {{ s.issue_count }} 個品質問題</p></div>
    <div v-else-if="s.kind === 'risk'"><p>{{ s.title }}</p><p class="text-xs text-muted">{{ s.recommendation }}</p></div>
    <div v-else-if="s.kind === 'agent'"><p class="line-clamp-4 whitespace-pre-wrap">{{ s.answer }}</p><p class="text-xs text-muted">依據工具：{{ (s.tools ?? []).map((t: any) => t.tool).join('、') }}</p></div>
    <div v-else-if="s.kind === 'eda'"><p class="text-xs text-muted">相關最高：{{ (s.top_correlations ?? []).slice(0, 3).map((p: any) => `${p.a}–${p.b} ${fmt(p.pearson)}`).join('；') }}</p></div>
    <div v-else-if="s.kind === 'feature_set'"><p>特徵集 {{ s.name }} v{{ s.version }}：{{ (s.outputs ?? []).slice(0, 8).join('、') }}</p></div>
  </div>
</template>
