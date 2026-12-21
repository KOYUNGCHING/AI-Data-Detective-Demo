<script setup lang="ts">
// R-08: risk evidence as a readable table instead of raw JSON (the JSON stays one click away)
import { computed } from 'vue'

const props = defineProps<{ evidence: Record<string, any> }>()

const LABEL: Record<string, string> = {
  count: '筆數', rate: '比例', unique: '不同值', units: '單位（出現次數）', spellings: '寫法', examples: '例子', ids: '範例 ID',
  layouts: '日期格式（筆數）', ambiguous: '日／月不明筆數', day_first_evidence: '日在前的證據', month_first_evidence: '月在前的證據',
  numeric_rate: '數字比例', correlation: '相關係數', share: '重要度占比', features: '欄位', columns: '欄位', column: '欄位',
  threshold: '門檻', value: '值', values: '值', experiment_id: '實驗', message_en: '原始英文訊息',
}
const isRate = (k: string) => /rate|share/.test(k)
function fmt(k: string, v: any): string {
  if (v == null) return '—'
  if (typeof v === 'boolean') return v ? '是' : '否'
  if (typeof v === 'number') return isRate(k) && v <= 1 ? `${(v * 100).toFixed(1)}%` : Number.isInteger(v) ? v.toLocaleString() : v.toFixed(4)
  if (Array.isArray(v)) return v.map(x => (typeof x === 'object' ? JSON.stringify(x) : String(x))).join('、')
  if (typeof v === 'object') return Object.entries(v).map(([a, b]) => Array.isArray(b) ? `${a}：${b.join(' / ')}` : `${a} × ${typeof b === 'object' ? JSON.stringify(b) : b}`).join('；')
  return String(v)
}
const rows = computed(() => {
  const flat: Record<string, any> = { ...(props.evidence.details ?? {}), ...Object.fromEntries(Object.entries(props.evidence).filter(([k]) => k !== 'details' && k !== 'message_en')) }
  return Object.entries(flat).filter(([, v]) => v !== undefined && v !== '' && !(Array.isArray(v) && !v.length))
    .map(([k, v]) => ({ k, label: LABEL[k] ?? k, value: fmt(k, v) }))
})
</script>

<template>
  <div>
    <table v-if="rows.length" class="w-full text-xs">
      <tbody>
        <tr v-for="r in rows" :key="r.k" class="border-t border-line/40 first:border-t-0">
          <th scope="row" class="w-32 py-1 pr-3 text-left align-top font-normal text-muted" :title="r.k">{{ r.label }}</th>
          <td class="py-1 break-words">{{ r.value }}</td>
        </tr>
      </tbody>
    </table>
    <p v-else class="text-xs text-muted">沒有額外的細節。</p>
    <p v-if="evidence.message_en" class="mt-1 text-[11px] text-muted">原始訊息：{{ evidence.message_en }}</p>
    <details class="mt-1 text-[11px]"><summary class="cursor-pointer text-muted">原始 JSON</summary>
      <pre class="mt-1 max-h-40 overflow-auto rounded bg-ink p-2 font-mono">{{ JSON.stringify(evidence, null, 1).slice(0, 2000) }}</pre></details>
  </div>
</template>
