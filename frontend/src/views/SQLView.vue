<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import CodeEditor from '@/components/editors/CodeEditor.vue'
import DataTable from '@/components/common/DataTable.vue'
import NeedDataset from '@/components/common/NeedDataset.vue'
import Notice from '@/components/common/Notice.vue'
import PlotChart from '@/components/charts/PlotChart.vue'
import AddToCase from '@/components/case/AddToCase.vue'
import { useAgentDock } from '@/stores/agentDock'

interface Tables { primary: { names: string[]; columns: { name: string; dtype: string }[] }; others: { name: string; dataset_id: string; columns: { name: string }[] }[] }
interface Result { result_id: string; columns: { name: string; type: string }[]; rows: unknown[][]; row_count: number; truncated: boolean; row_limit: number; elapsed_ms: number }
interface HistoryItem { id: string; sql: string; name: string | null; saved: boolean; status: string; row_count: number; elapsed_ms: number; error: string | null; created_at: string }

const ws = useWorkspace()
const sql = ref('SELECT *\nFROM data\nLIMIT 100')
const tables = ref<Tables | null>(null)
const result = ref<Result | null>(null)
const err = ref<string | null>(null)
const dock = useAgentDock()
// SQL the assistant wrote (「放進 SQL Editor」) lands here; it is not run until you press 執行
watch(() => dock.pendingCode, c => { if (c?.language === 'sql') { sql.value = c.code; dock.pendingCode = null } }, { immediate: true })
function askAI() {
  dock.ask(err.value ? '這段 SQL 為什麼錯？請幫我修正' : '幫我檢查這段 SQL，有沒有可以改進的地方？', { agent: 'sql', sql: sql.value, error: err.value ?? undefined })
}
const running = ref(false)
const history = ref<HistoryItem[]>([])
const tab = ref<'history' | 'saved'>('history')
const chart = ref({ type: 'bar', x: '', y: '' })
const joinOthers = ref<string[]>([])

async function loadMeta() {
  if (!ws.datasetId) return
  tables.value = await api.get<Tables>('/sql/tables', { dataset_id: ws.datasetId, version_id: ws.versionId })
  await loadHistory()
}
async function loadHistory() {
  history.value = await api.get<HistoryItem[]>('/sql/history', { dataset_id: ws.datasetId, saved_only: tab.value === 'saved' })
}
watch(() => [ws.datasetId, ws.versionId], loadMeta, { immediate: true })
watch(tab, loadHistory)

const completions = computed(() => {
  if (!tables.value) return []
  return [
    ...tables.value.primary.names.map(n => ({ label: n, kind: 'table' as const, detail: '目前資料集' })),
    ...tables.value.primary.columns.map(c => ({ label: c.name, kind: 'column' as const, detail: c.dtype })),
    ...tables.value.others.map(o => ({ label: o.name, kind: 'table' as const, detail: '其他資料集' })),
  ]
})

async function run() {
  running.value = true; err.value = null
  try {
    result.value = await api.post<Result>('/sql/execute', { dataset_id: ws.datasetId, version_id: ws.versionId, query: sql.value, extra_dataset_ids: joinOthers.value })
    const cols = result.value.columns
    chart.value.x = cols[0]?.name ?? ''
    chart.value.y = cols.find(c => /INT|DOUBLE|DECIMAL|FLOAT|BIGINT/i.test(c.type) && c.name !== chart.value.x)?.name ?? ''
  } catch (e) { err.value = (e as Error).message; result.value = null } finally { running.value = false; loadHistory() }
}
function insertCol(name: string) {
  sql.value += ' ' + (/^[A-Za-z_]\w*$/.test(name) ? name : `"${name}"`)
}
async function save() {
  const name = prompt('查詢名稱')
  if (!name) return
  await api.post('/sql/saved', { dataset_id: ws.datasetId, version_id: ws.versionId, name, query: sql.value })
  tab.value = 'saved'; await loadHistory()
}
function exportCsv() {
  if (!result.value) return
  const esc = (v: unknown) => v === null || v === undefined ? '' : /[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : String(v)
  const csv = [result.value.columns.map(c => esc(c.name)).join(','), ...result.value.rows.map(r => r.map(esc).join(','))].join('\n')
  const a = document.createElement('a')
  a.href = URL.createObjectURL(new Blob(['﻿' + csv], { type: 'text/csv' }))
  a.download = `${result.value.result_id}.csv`
  a.click()
}
const chartSpec = computed(() => {
  if (!result.value || !chart.value.x || !chart.value.y) return null
  const xi = result.value.columns.findIndex(c => c.name === chart.value.x)
  const yi = result.value.columns.findIndex(c => c.name === chart.value.y)
  const rows = result.value.rows.slice(0, 2000)
  return {
    data: [{ type: chart.value.type === 'line' ? 'scatter' : chart.value.type, mode: chart.value.type === 'line' ? 'lines+markers' : chart.value.type === 'scatter' ? 'markers' : undefined, x: rows.map(r => r[xi]), y: rows.map(r => r[yi]) }],
    layout: { title: { text: `${chart.value.y} by ${chart.value.x}` }, xaxis: { title: { text: chart.value.x } }, yaxis: { title: { text: chart.value.y } } },
  }
})
</script>

<template>
  <NeedDataset>
    <div class="mx-auto grid max-w-7xl gap-5 xl:grid-cols-[1fr_18rem]">
      <div class="min-w-0 space-y-4">
        <section class="panel p-4">
          <CodeEditor v-model="sql" language="sql" :completions="completions" @run="run" />
          <div class="mt-3 flex flex-wrap items-center gap-2">
            <button class="btn btn-primary" :disabled="running" @click="run">{{ running ? '執行中…' : '執行（Ctrl+Enter）' }}</button>
            <button class="btn" @click="save">儲存查詢</button>
            <button class="btn" title="帶著目前的 SQL 與錯誤訊息問 SQL 工程師" @click="askAI">🗄 問 AI</button>
            <span class="ml-auto text-xs text-muted">唯讀執行 · 只能查詢已上傳的資料集 · 逾時與列數有上限</span>
          </div>
        </section>
        <Notice v-if="err" kind="error" title="查詢失敗"><span class="font-mono text-[12.5px]">{{ err }}</span></Notice>
        <section v-if="result" class="panel p-4">
          <div class="mb-3 flex flex-wrap items-center gap-3 text-sm">
            <span class="num">{{ result.row_count.toLocaleString() }} 列</span>
            <span class="num text-muted">{{ result.elapsed_ms }} ms</span>
            <span v-if="result.truncated" class="text-evidence">結果已截斷到 {{ result.row_limit.toLocaleString() }} 列</span>
            <AddToCase class="ml-auto" source-type="query" :source-id="result.result_id" default-title="SQL 查詢結果" />
            <button class="btn" @click="exportCsv">匯出 CSV</button>
          </div>
          <DataTable :columns="result.columns.map(c => ({ name: c.name, dtype: c.type }))" :rows="result.rows" max-height="380px" />
          <div class="mt-4 flex flex-wrap items-end gap-3 border-t border-line pt-4">
            <h3 class="mr-2">視覺化</h3>
            <select v-model="chart.type" class="field" aria-label="圖表類型"><option value="bar">長條圖</option><option value="line">折線圖</option><option value="scatter">散佈圖</option></select>
            <label class="text-xs text-muted">X <select v-model="chart.x" class="field ml-1"><option v-for="c in result.columns" :key="c.name">{{ c.name }}</option></select></label>
            <label class="text-xs text-muted">Y <select v-model="chart.y" class="field ml-1"><option v-for="c in result.columns" :key="c.name">{{ c.name }}</option></select></label>
          </div>
          <PlotChart v-if="chartSpec" class="mt-2" :spec="chartSpec" :caption="`來源：SQL 結果 ${result.result_id}（版本 v${ws.version?.version_number}）`" />
        </section>
      </div>

      <aside class="space-y-4">
        <section v-if="tables" class="panel p-4">
          <h3>可查詢的資料表</h3>
          <p class="mt-1 font-mono text-[12.5px] text-evidence">{{ tables.primary.names.join(' / ') }}</p>
          <ul class="mt-2 max-h-56 overflow-auto text-xs">
            <li v-for="c in tables.primary.columns" :key="c.name" class="flex justify-between gap-2 py-0.5">
              <button class="truncate font-mono hover:text-evidence" @click="insertCol(c.name)">{{ c.name }}</button>
              <span class="text-muted">{{ c.dtype }}</span>
            </li>
          </ul>
          <template v-if="tables.others.length">
            <p class="mt-3 text-xs text-muted">一起開放查詢（JOIN 用）</p>
            <label v-for="o in tables.others" :key="o.dataset_id" class="mt-1 flex items-center gap-2 font-mono text-xs">
              <input v-model="joinOthers" type="checkbox" :value="o.dataset_id" /> {{ o.name }}
            </label>
          </template>
        </section>
        <section class="panel p-4">
          <div class="flex gap-1">
            <button class="chip" :class="tab === 'history' ? '!border-evidence !text-evidence' : ''" @click="tab = 'history'">歷史</button>
            <button class="chip" :class="tab === 'saved' ? '!border-evidence !text-evidence' : ''" @click="tab = 'saved'">已儲存</button>
          </div>
          <ul class="mt-3 max-h-96 space-y-2 overflow-auto">
            <li v-for="h in history" :key="h.id">
              <button class="w-full rounded border border-line/60 p-2 text-left hover:border-muted" @click="sql = h.sql">
                <span v-if="h.name" class="block text-sm font-medium">{{ h.name }}</span>
                <span class="line-clamp-2 block font-mono text-[11.5px] text-fg/80">{{ h.sql }}</span>
                <span class="text-[11px]" :class="h.status === 'failed' ? 'text-danger' : 'text-muted'">{{ h.status === 'failed' ? '失敗' : h.status === 'saved' ? '已儲存' : `${h.row_count} 列 · ${h.elapsed_ms.toFixed(0)} ms` }}</span>
              </button>
            </li>
            <li v-if="!history.length" class="text-sm text-muted">尚無紀錄。</li>
          </ul>
        </section>
      </aside>
    </div>
  </NeedDataset>
</template>
