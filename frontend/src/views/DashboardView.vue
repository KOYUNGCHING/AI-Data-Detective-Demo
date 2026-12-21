<script setup lang="ts">
// Phase 5 — drag & resize dashboard on a 12-column grid, with undo/redo, autosave (revision-checked),
// live/snapshot widgets, dashboard filters, publish and HTML export.
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '@/services/api'
import { useInvestigation } from '@/stores/investigation'
import { useWorkspace } from '@/stores/workspace'
import { useAuth } from '@/stores/auth'
import type { Evidence } from '@/types/investigation'
import type { PlotSpec } from '@/types'
import PlotChart from '@/components/charts/PlotChart.vue'
import EvidenceSnapshot from '@/components/case/EvidenceSnapshot.vue'
import CommentThread from '@/components/collab/CommentThread.vue'
import Notice from '@/components/common/Notice.vue'

interface Item { widget_id: string; x: number; y: number; w: number; h: number }
interface Widget { id: string; type: string; title: string; config: Record<string, any>; refresh_mode: string; data: Record<string, any> }
interface Dash { id: string; title: string; description: string; case_id: string | null; layout: Item[]; filters: { column: string; op: string; value: any }[]; revision: number; published_revision: number | null; widgets: Widget[] }

const route = useRoute()
const router = useRouter()
const inv = useInvestigation()
const ws = useWorkspace()
const auth = useAuth()
const list = ref<{ id: string; title: string; updated_at: string }[]>([])
const dash = ref<Dash | null>(null)
const layout = ref<Item[]>([])
const editing = ref(true)
const err = ref<string | null>(null)
const conflict = ref(false)
const saving = ref<'idle' | 'pending' | 'saved'>('idle')
const undoStack = ref<string[]>([])
const redoStack = ref<string[]>([])
const grid = ref<HTMLDivElement | null>(null)
const width = ref(1000)
const ROW = 70, GAP = 10, COLS = 12
let ro: ResizeObserver | null = null
let saveTimer: number | undefined

onMounted(async () => {
  await loadList()
  const want = typeof route.query.id === 'string' ? route.query.id : list.value[0]?.id
  if (want) await open(want)
  ro = new ResizeObserver(() => { width.value = grid.value?.clientWidth ?? 1000 })
  if (grid.value) ro.observe(grid.value)
  window.addEventListener('keydown', onKey)
})
onBeforeUnmount(() => { ro?.disconnect(); window.removeEventListener('keydown', onKey); clearTimeout(saveTimer) })
watch(grid, g => { if (g && ro) { ro.observe(g); width.value = g.clientWidth } })

async function loadList() { list.value = await api.get('/dashboards') }
async function open(id: string) {
  err.value = null; conflict.value = false
  try {
    dash.value = await api.get<Dash>(`/dashboards/${id}`)
    layout.value = dash.value.layout.map(i => ({ ...i }))
    undoStack.value = []; redoStack.value = []
    if (route.query.id !== id) router.replace({ query: { id } })
  } catch (e) { err.value = (e as Error).message }
}
function apply(d: Dash) { dash.value = d; layout.value = d.layout.map(i => ({ ...i })) }
async function create() {
  const title = prompt('Dashboard 名稱', inv.current ? `${inv.current.title} 儀表板` : '新 Dashboard')
  if (!title) return
  const d = await api.post<Dash>('/dashboards', { title, case_id: inv.caseId })
  await loadList(); await open(d.id)
}
async function call<T>(fn: () => Promise<T>): Promise<T | undefined> {
  err.value = null
  try { return await fn() } catch (e) {
    const x = e as Error & { code?: string }
    if (x.code === 'REVISION_CONFLICT') conflict.value = true
    else err.value = x.message
  }
}

// ---------------------------------------------------------------- grid geometry
const stacked = computed(() => width.value < 700)
const colW = computed(() => (width.value + GAP) / COLS)
const height = computed(() => Math.max(4, ...layout.value.map(i => i.y + i.h)) * ROW + 40)
const byId = computed(() => Object.fromEntries((dash.value?.widgets ?? []).map(w => [w.id, w])))
const ordered = computed(() => [...layout.value].sort((a, b) => a.y - b.y || a.x - b.x))
function box(i: Item) {
  return { left: `${i.x * colW.value}px`, top: `${i.y * ROW}px`, width: `${i.w * colW.value - GAP}px`, height: `${i.h * ROW - GAP}px` }
}
function hits(a: Item, b: Item) { return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h }
function compact(items: Item[], pinned?: string): Item[] {
  const placed: Item[] = []
  const first = items.filter(i => i.widget_id === pinned)
  const rest = items.filter(i => i.widget_id !== pinned).sort((a, b) => a.y - b.y || a.x - b.x)
  for (const it of first) placed.push({ ...it })
  for (const it of rest) {
    const cur = { ...it, y: 0 }
    while (placed.some(p => hits(cur, p))) cur.y += 1
    placed.push(cur)
  }
  if (pinned) { // let the pinned item float up too, now that others moved around it
    const p = placed.find(x => x.widget_id === pinned)!
    while (p.y > 0 && !placed.some(o => o !== p && hits({ ...p, y: p.y - 1 }, o))) p.y -= 1
  }
  return placed
}
let drag: { id: string; mode: 'move' | 'resize'; sx: number; sy: number; orig: Item; before: string } | null = null
function startDrag(e: PointerEvent, it: Item, mode: 'move' | 'resize') {
  if (!editing.value || stacked.value) return
  e.preventDefault()
  ;(e.target as HTMLElement).setPointerCapture(e.pointerId)
  drag = { id: it.widget_id, mode, sx: e.clientX, sy: e.clientY, orig: { ...it }, before: JSON.stringify(layout.value) }
}
function onMove(e: PointerEvent) {
  if (!drag) return
  const dx = Math.round((e.clientX - drag.sx) / colW.value), dy = Math.round((e.clientY - drag.sy) / ROW)
  const o = drag.orig
  const next = drag.mode === 'move'
    ? { ...o, x: Math.min(COLS - o.w, Math.max(0, o.x + dx)), y: Math.max(0, o.y + dy) }
    : { ...o, w: Math.min(COLS - o.x, Math.max(2, o.w + dx)), h: Math.min(20, Math.max(1, o.h + dy)) }
  const others = layout.value.filter(i => i.widget_id !== drag!.id)
  layout.value = compact([next, ...others], drag.id)
}
function endDrag() {
  if (!drag) return
  if (JSON.stringify(layout.value) !== drag.before) { undoStack.value.push(drag.before); redoStack.value = []; scheduleSave() }
  drag = null
}
function nudge(it: Item, dx: number, dy: number, resize = false) {
  const before = JSON.stringify(layout.value)
  const next = resize ? { ...it, w: Math.min(COLS - it.x, Math.max(2, it.w + dx)), h: Math.max(1, it.h + dy) }
    : { ...it, x: Math.min(COLS - it.w, Math.max(0, it.x + dx)), y: Math.max(0, it.y + dy) }
  layout.value = compact([next, ...layout.value.filter(i => i.widget_id !== it.widget_id)], it.widget_id)
  undoStack.value.push(before); redoStack.value = []; scheduleSave()
}
function onItemKey(e: KeyboardEvent, it: Item) {
  const m: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }
  if (m[e.key] && editing.value) { e.preventDefault(); nudge(it, m[e.key][0], m[e.key][1], e.shiftKey) }
}
function undo() { const s = undoStack.value.pop(); if (s) { redoStack.value.push(JSON.stringify(layout.value)); layout.value = JSON.parse(s); scheduleSave() } }
function redo() { const s = redoStack.value.pop(); if (s) { undoStack.value.push(JSON.stringify(layout.value)); layout.value = JSON.parse(s); scheduleSave() } }
function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape' && adding.value) { adding.value = false; return }
  if (!(e.ctrlKey || e.metaKey) || (e.target as HTMLElement)?.closest('input,textarea,select')) return
  if (e.key.toLowerCase() === 'z') { e.preventDefault(); if (e.shiftKey) redo(); else undo() }
  if (e.key.toLowerCase() === 'y') { e.preventDefault(); redo() }
}
function scheduleSave() {
  saving.value = 'pending'
  clearTimeout(saveTimer)
  saveTimer = window.setTimeout(async () => {
    if (!dash.value) return
    const d = await call(() => api.put<Dash>(`/dashboards/${dash.value!.id}/layout`, { revision: dash.value!.revision, layout: layout.value }))
    if (d) { dash.value = { ...dash.value!, revision: d.revision, layout: d.layout }; saving.value = 'saved' }
  }, 800)
}

// ---------------------------------------------------------------- widgets
const evidence = ref<Evidence[]>([])
const adding = ref(false)
const kpi = ref({ dataset_id: '', column: '', agg: 'mean' })
const table = ref({ dataset_id: '', sql: 'select * from data limit 20' })
const textMd = ref('')
const KINDS = [
  { type: 'evidence', icon: '🗂', label: '證據', mode: '快照', desc: '案件裡的一張證據卡' },
  { type: 'chart', icon: '📈', label: '圖表', mode: '快照', desc: '統計、EDA、ML、SHAP 的圖' },
  { type: 'kpi', icon: '🔢', label: 'KPI', mode: '即時', desc: '一個大數字，例如平均租金' },
  { type: 'table', icon: '▦', label: 'SQL 表格', mode: '即時', desc: '用 SQL 查出的表' },
  { type: 'text', icon: '✎', label: '文字', mode: '靜態', desc: '說明、結論、注意事項' },
  { type: 'risk_summary', icon: '⚠', label: '風險摘要', mode: '即時', desc: '各面向未處理的問題數' },
] as const
const AGG: Record<string, string> = { mean: '平均', median: '中位數', sum: '總和', min: '最小', max: '最大', nunique: '不重複數', count: '列數' }
const SQL_EXAMPLES = [
  { label: '前 20 列', sql: 'select * from data limit 20' },
  { label: '分組平均', sql: 'select district, count(*) as n, round(avg(monthly_rent)) as avg_rent\nfrom data group by district order by avg_rent desc' },
  { label: '缺值數', sql: 'select count(*) - count(monthly_rent) as missing_rent from data' },
]
const kind = ref<string>('evidence')
interface ChartSource { id: string; title: string; source_kind: string; source_label: string; version_number: number | null }
const charts = ref<ChartSource[]>([])
const chartsLoaded = ref(false)
const chartDs = ref('')
const chartQ = ref('')
const alsoEvidence = ref(true)
const shownCharts = computed(() => charts.value.filter(c => !chartQ.value || c.title.toLowerCase().includes(chartQ.value.toLowerCase())))
async function loadCharts() {
  chartsLoaded.value = false
  charts.value = chartDs.value ? await api.get<ChartSource[]>('/dashboards/chart-sources', { dataset_id: chartDs.value }) : []
  chartsLoaded.value = true
}
function pickKind(k: string) { kind.value = k; if (k === 'chart' && !chartsLoaded.value) loadCharts() }
async function openAdd() {
  adding.value = true
  kpi.value.dataset_id = table.value.dataset_id = chartDs.value = ws.datasetId ?? ws.datasets[0]?.id ?? ''
  evidence.value = inv.caseId ? await api.get<Evidence[]>(`/cases/${inv.caseId}/evidence`) : []
  if (inv.caseId && !evidence.value.length) pickKind('chart')
}
async function addChart(id: string) {
  await add('chart', { source_id: id })
  if (alsoEvidence.value && inv.caseId && !evidenceCharts.value.some(c => c.id === id)) {
    try {
      await api.post(`/cases/${inv.caseId}/evidence`, { source_type: 'chart', source_id: id })
      evidence.value = await api.get<Evidence[]>(`/cases/${inv.caseId}/evidence`)
    } catch { /* the widget is in; evidence is a convenience */ }
  }
}
const evidenceCharts = computed(() => evidence.value.flatMap(e => {
  const out: { id: string; title: string }[] = []
  if (e.source_type === 'chart') out.push({ id: e.source_id, title: e.title })
  for (const c of (e.snapshot.chart_ids ?? []) as string[]) out.push({ id: c, title: `${e.title} 的圖` })
  return out
}))
const kpiColumns = computed(() => ws.datasets.find(d => d.id === kpi.value.dataset_id)?.active_version?.schema?.map(c => c.name) ?? [])
const flashId = ref<string | null>(null)
async function add(type: string, payload: Record<string, unknown>) {
  if (!dash.value) return
  const before = new Set(dash.value.widgets.map(w => w.id))
  const d = await call(() => api.post<Dash>(`/dashboards/${dash.value!.id}/widgets`, { revision: dash.value!.revision, type, ...payload }))
  if (!d) return
  apply(d)
  const fresh = d.widgets.find(w => !before.has(w.id))
  if (fresh) {
    flashId.value = fresh.id
    await nextTick()
    document.querySelector(`[data-wid="${fresh.id}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    window.setTimeout(() => { if (flashId.value === fresh.id) flashId.value = null }, 1800)
  }
}
// R-15: rename a widget in place (double-click the title or ✎; Enter saves, Esc cancels)
const titleEdit = ref<{ id: string; text: string } | null>(null)
function rename(w: Widget) {
  if (!auth.can('analyst')) return
  titleEdit.value = { id: w.id, text: w.title }
  nextTick(() => (document.getElementById(`wt-${w.id}`) as HTMLInputElement | null)?.select())
}
async function saveTitle() {
  const e = titleEdit.value
  titleEdit.value = null
  const w = e && byId.value[e.id]
  const t = e?.text.trim()
  if (!w || !t || t === w.title || !dash.value) return
  const d = await call(() => api.patch<Dash>(`/dashboard-widgets/${w.id}`, { revision: dash.value!.revision, title: t.slice(0, 120) }))
  if (d) apply(d)
}
const dsName = (id: string | null | undefined) => ws.datasets.find(d => d.id === id)?.name ?? ''
async function remove(w: Widget) {
  if (!dash.value || !confirm(`從 Dashboard 移除「${w.title}」？（來源結果不受影響）`)) return
  const d = await call(() => api.del<Dash>(`/dashboard-widgets/${w.id}`, { revision: dash.value!.revision }))
  if (d) apply(d)
}

// ---------------------------------------------------------------- filters, publish, export
const filterCols = ref<{ column: string; kind: string; values: string[]; min: number | null; max: number | null }[]>([])
const newFilter = ref({ column: '', op: 'eq', value: '' })
async function loadFilterCols() { if (dash.value) filterCols.value = await api.get(`/dashboards/${dash.value.id}/filter-columns`) }
async function setFilters(filters: Dash['filters']) {
  if (!dash.value) return
  const d = await call(() => api.patch<Dash>(`/dashboards/${dash.value!.id}`, { revision: dash.value!.revision, filters }))
  if (d) apply(d)
}
function addFilter() {
  if (!dash.value || !newFilter.value.column) return
  const f = newFilter.value
  const value = f.op === 'between' ? f.value.split(',').map(Number) : f.op === 'in' ? f.value.split(',').map(s => s.trim()) : f.value
  setFilters([...dash.value.filters, { column: f.column, op: f.op, value }])
  newFilter.value = { column: '', op: 'eq', value: '' }
}
async function publish() {
  const note = prompt('發布說明（例如：期末 Demo 版本）', '')
  if (note === null || !dash.value) return
  await call(() => api.post(`/dashboards/${dash.value!.id}/publish`, { note }))
  await open(dash.value.id)
}
async function exportHtml() {
  if (!dash.value) return
  const r = await call(() => api.post<{ revision: number }>(`/dashboards/${dash.value!.id}/export`))
  if (r) window.open(api.url(`/dashboards/${dash.value.id}/html`, { revision: r.revision }), '_blank', 'noopener')
}
function addToReport() {
  if (dash.value) router.push({ path: '/reports', query: { dashboard: dash.value.id } })
}
async function renameDash() {
  if (!dash.value) return
  const t = prompt('Dashboard 名稱', dash.value.title)
  if (!t || t === dash.value.title) return
  const d = await call(() => api.patch<Dash>(`/dashboards/${dash.value!.id}`, { revision: dash.value!.revision, title: t }))
  if (d) { dash.value = d; await loadList() }
}
async function removeDash() {
  if (!dash.value || !confirm(`刪除 Dashboard「${dash.value.title}」？\n所有元件、發布版本與留言都會一起刪除，無法復原。（來源的分析結果與證據不受影響）`)) return
  await api.del(`/dashboards/${dash.value.id}`); dash.value = null; await loadList(); router.replace({ query: {} })
}
const fmt = (v: unknown) => typeof v === 'number' ? Number(v.toPrecision(6)).toLocaleString() : String(v ?? '—')
const md = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/\n/g, '<br>')
</script>

<template>
  <div class="mx-auto max-w-[1400px] space-y-4">
    <Notice v-if="err" kind="error">{{ err }}</Notice>
    <Notice v-if="conflict" kind="warning">這個 Dashboard 已在其他地方被修改（例如另一個分頁）。<button class="ml-2 underline" @click="dash && open(dash.id)">重新載入最新版本</button></Notice>
    <div class="flex flex-wrap items-center gap-2">
      <select class="field w-64" :value="dash?.id ?? ''" :title="dash?.title" aria-label="選擇 Dashboard" @change="open(($event.target as HTMLSelectElement).value)">
        <option v-if="!list.length" value="">（尚無 Dashboard）</option>
        <option v-for="d in list" :key="d.id" :value="d.id">{{ d.title }}</option>
      </select>
      <button v-if="auth.can('analyst')" class="btn" @click="create">新 Dashboard</button>
      <template v-if="dash">
        <div class="flex overflow-hidden rounded border border-line text-xs" role="group" aria-label="模式">
          <button class="px-2 py-1" :class="editing ? 'bg-raised text-fg' : 'text-muted'" :disabled="!auth.can('analyst')" @click="editing = true">編輯</button>
          <button class="px-2 py-1" :class="!editing ? 'bg-raised text-fg' : 'text-muted'" @click="editing = false">檢視</button>
        </div>
        <template v-if="editing && auth.can('analyst')">
          <button class="btn btn-primary" @click="openAdd">＋ 加入元件</button>
          <button class="btn !px-2 text-xs" :disabled="!undoStack.length" title="復原（Ctrl+Z）" @click="undo">↶ 復原</button>
          <button class="btn !px-2 text-xs" :disabled="!redoStack.length" title="重做（Ctrl+Y 或 Ctrl+Shift+Z）" @click="redo">↷ 重做</button>
          <span class="text-xs text-muted">{{ saving === 'pending' ? '儲存中…' : saving === 'saved' ? '已自動儲存' : '' }}</span>
        </template>
        <span class="ml-auto flex gap-2">
          <button v-if="auth.can('analyst')" class="btn" @click="publish">發布{{ dash.published_revision ? `（r${dash.published_revision}）` : '' }}</button>
          <button v-if="dash.case_id" class="btn" @click="addToReport">加入報告</button>
          <button class="btn" @click="exportHtml">匯出 HTML／列印</button>
          <details v-if="auth.can('analyst')" class="relative">
            <summary class="btn !px-2 list-none" aria-label="更多動作" title="更多動作">⋯</summary>
            <div class="panel absolute right-0 z-30 mt-1 w-44 p-1 text-sm shadow-lg">
              <button class="w-full rounded px-2 py-1.5 text-left hover:bg-raised" @click="renameDash">重新命名</button>
              <button class="w-full rounded px-2 py-1.5 text-left text-danger hover:bg-raised" @click="removeDash">刪除這個 Dashboard…</button>
            </div>
          </details>
        </span>
      </template>
    </div>

    <p v-if="!dash" class="text-muted">建立一個 Dashboard，把證據、圖表（含統計診斷圖與 SHAP）、KPI、SQL 表格與風險摘要拖拉排版成一頁。</p>
    <template v-else>
      <section class="panel flex flex-wrap items-center gap-2 p-3 text-sm">
        <span class="text-xs text-muted">篩選（只套用在即時元件）</span>
        <span v-for="(f, i) in dash.filters" :key="i" class="chip !border-evidence text-evidence">{{ f.column }} {{ f.op }} {{ Array.isArray(f.value) ? f.value.join(',') : f.value }}
          <button v-if="auth.can('analyst')" class="ml-1" :aria-label="`移除篩選 ${f.column}`" @click="setFilters(dash.filters.filter((_, j) => j !== i))">×</button></span>
        <template v-if="auth.can('analyst')">
          <select v-model="newFilter.column" class="field w-36 !py-0.5 text-xs" aria-label="篩選欄位" @focus="loadFilterCols"><option value="">欄位…</option><option v-for="c in filterCols" :key="c.column" :value="c.column">{{ c.column }}</option></select>
          <select v-model="newFilter.op" class="field w-24 !py-0.5 text-xs" aria-label="條件"><option value="eq">=</option><option value="neq">≠</option><option value="in">屬於</option><option value="gte">≥</option><option value="lte">≤</option><option value="between">介於</option></select>
          <input v-model="newFilter.value" class="field w-40 !py-0.5 text-xs" list="flt-values" placeholder="值（多個用逗號）" aria-label="篩選值" />
          <datalist id="flt-values"><option v-for="v in filterCols.find(c => c.column === newFilter.column)?.values ?? []" :key="v" :value="v" /></datalist>
          <button class="btn !py-0.5 text-xs" :disabled="!newFilter.column" @click="addFilter">加入</button>
        </template>
      </section>

      <div ref="grid" class="relative" :style="stacked ? {} : { height: `${height}px` }" @pointermove="onMove" @pointerup="endDrag" @pointercancel="endDrag">
        <component :is="'div'" v-for="it in (stacked ? ordered : layout)" :key="it.widget_id"
                   :data-wid="it.widget_id"
                   class="panel flex flex-col overflow-hidden" :class="[stacked ? 'mb-3' : 'absolute transition-[left,top,width,height] duration-100', flashId === it.widget_id ? 'ring-2 ring-evidence' : '']"
                   :style="stacked ? { minHeight: `${it.h * ROW}px` } : box(it)" :tabindex="editing ? 0 : -1"
                   :aria-label="`${byId[it.widget_id]?.title}，位置 ${it.x},${it.y}，大小 ${it.w}×${it.h}${editing ? '；方向鍵移動、Shift+方向鍵調整大小' : ''}`"
                   @keydown="onItemKey($event, it)">
          <header class="flex items-center gap-1.5 border-b border-line/60 px-2.5 py-1.5 text-xs" :class="editing && !stacked ? 'cursor-grab' : ''" @pointerdown="startDrag($event, it, 'move')">
            <span v-if="editing && !stacked" class="text-muted" aria-hidden="true">⠿</span>
            <input v-if="titleEdit?.id === it.widget_id" :id="`wt-${it.widget_id}`" v-model="titleEdit.text" class="field min-w-0 flex-1 !py-0 text-xs" aria-label="元件標題（Enter 儲存、Esc 取消）"
                   maxlength="120" @pointerdown.stop @keydown.enter.prevent="saveTitle" @keydown.esc.prevent="titleEdit = null" @blur="saveTitle" />
            <span v-else class="min-w-0 flex-1 truncate font-medium text-fg" :title="`${byId[it.widget_id]?.title}${auth.can('analyst') ? '（雙擊改名）' : ''}`"
                  @dblclick="rename(byId[it.widget_id])">{{ byId[it.widget_id]?.title }}</span>
            <span class="chip !py-0 text-[10.5px]" :title="byId[it.widget_id]?.refresh_mode === 'live' ? '每次開啟重新計算，會套用篩選' : '建立時的快照'">{{ byId[it.widget_id]?.refresh_mode === 'live' ? '即時' : '快照' }}</span>
            <span v-if="byId[it.widget_id]?.data?.version_number" class="chip !py-0 text-[10.5px]" :class="byId[it.widget_id]?.data?.version_status === 'older_version' ? '!border-evidence text-evidence' : ''"
                  :title="byId[it.widget_id]?.data?.version_status === 'older_version' ? '資料集已有更新的版本，這個元件顯示的是舊版本的結果' : '目前版本'">v{{ byId[it.widget_id]?.data?.version_number }}{{ byId[it.widget_id]?.data?.version_status === 'older_version' ? ' 舊' : '' }}</span>
            <button v-if="auth.can('analyst') && titleEdit?.id !== it.widget_id" class="px-1 text-muted hover:text-fg" aria-label="重新命名元件" title="重新命名" @pointerdown.stop @click="rename(byId[it.widget_id])">✎</button>
            <template v-if="editing && auth.can('analyst')">
              <button class="px-1 text-muted hover:text-danger" aria-label="移除元件" @pointerdown.stop @click="remove(byId[it.widget_id])">×</button>
            </template>
          </header>
          <div v-if="byId[it.widget_id]" class="min-h-0 flex-1 overflow-auto p-2.5 text-sm">
            <template v-for="w in [byId[it.widget_id]]" :key="w.id">
              <p v-if="w.data.error" class="text-danger">{{ w.data.error }}</p>
              <PlotChart v-else-if="w.type === 'chart' && w.data.spec" :spec="w.data.spec as PlotSpec" :height="Math.max(140, it.h * ROW - 70)" />
              <EvidenceSnapshot v-else-if="w.type === 'evidence'" :snapshot="w.data.evidence.snapshot" compact />
              <div v-else-if="w.type === 'kpi'" class="flex h-full flex-col justify-center">
                <p class="num text-3xl text-evidence">{{ fmt(w.data.value) }}</p>
                <p class="text-xs text-muted">{{ w.config.agg }}（{{ w.config.column ?? '列數' }}）· {{ w.data.rows }} 列<span v-if="w.data.filters_applied?.length"> · 已篩選</span></p>
              </div>
              <table v-else-if="w.type === 'table'" class="w-full text-xs">
                <thead class="sticky -top-2.5 z-10 bg-panel"><tr><th v-for="c in w.data.columns" :key="c" class="whitespace-nowrap py-1 pr-2 text-left font-medium text-muted">{{ c }}</th></tr></thead>
                <tbody><tr v-for="(r, i) in w.data.rows" :key="i" class="border-t border-line/40"><td v-for="(x, j) in r" :key="j" class="num pr-2">{{ fmt(x) }}</td></tr></tbody>
              </table>
              <div v-else-if="w.type === 'text'" v-html="md(w.data.markdown ?? '')" />
              <ul v-else-if="w.type === 'risk_summary'" class="space-y-0.5">
                <li v-for="(d, k) in w.data.summary.by_dimension" :key="k" class="flex justify-between"><span>{{ d.label }}</span><span class="num" :class="d.open ? 'text-evidence' : 'text-muted'">{{ d.open }}</span></li>
              </ul>
            </template>
          </div>
          <div v-if="editing && !stacked" class="absolute bottom-0 right-0 h-4 w-4 cursor-se-resize" aria-hidden="true" @pointerdown.stop="startDrag($event, it, 'resize')">
            <svg viewBox="0 0 10 10" class="h-full w-full text-muted"><path d="M9 3 L3 9 M9 6 L6 9" stroke="currentColor" stroke-width="1.2" /></svg>
          </div>
        </component>
        <p v-if="!layout.length" class="py-10 text-center text-muted">按「＋ 加入元件」開始。</p>
      </div>

      <!-- R-03: the「加入元件」drawer — six widget types up front, every list has an empty state that says where to go. -->
      <aside v-if="adding" class="panel fixed inset-y-0 right-0 z-40 flex w-full max-w-[440px] flex-col rounded-none border-y-0 border-r-0 shadow-2xl" role="dialog" aria-label="加入元件">
        <div class="flex items-center border-b border-line px-4 py-3"><h2 class="mr-auto">加入元件</h2>
          <button class="btn !px-2 !py-0.5 text-xs" aria-label="關閉" @click="adding = false">關閉 Esc</button></div>
        <div class="min-h-0 flex-1 space-y-4 overflow-y-auto p-4">
          <div class="grid grid-cols-2 gap-2">
            <button v-for="k in KINDS" :key="k.type" class="rounded border p-2.5 text-left transition-colors"
                    :class="kind === k.type ? 'border-evidence bg-evidence-soft' : 'border-line hover:border-muted'" :aria-pressed="kind === k.type" @click="pickKind(k.type)">
              <span class="flex items-center gap-1.5 text-sm font-medium"><span aria-hidden="true">{{ k.icon }}</span>{{ k.label }}
                <span class="chip ml-auto !py-0 text-[10.5px]">{{ k.mode }}</span></span>
              <span class="mt-0.5 block text-xs text-muted">{{ k.desc }}</span>
            </button>
          </div>

          <div v-if="kind === 'evidence'" class="space-y-2">
            <h3>證據（目前案件）</h3>
            <Notice v-if="!inv.caseId">先在頂端選擇案件，證據屬於案件。</Notice>
            <template v-else>
              <ul class="space-y-1 text-sm">
                <li v-for="e in evidence" :key="e.id" class="flex items-center gap-2 rounded border border-line/60 px-2 py-1.5"><span class="min-w-0 flex-1 truncate" :title="e.title">{{ e.title }}</span>
                  <button class="btn !py-0 text-xs" @click="add('evidence', { source_id: e.id })">加入</button></li>
              </ul>
              <div v-if="!evidence.length" class="rounded border border-dashed border-line p-3 text-sm text-muted">
                這個案件還沒有證據。在 EDA、統計、SQL、ML 或 SHAP 的結果上按「＋ 證據」後，就會出現在這裡。
                <div class="mt-2 flex flex-wrap gap-2"><RouterLink class="btn !py-0.5 text-xs" to="/statistics">前往統計檢定</RouterLink><RouterLink class="btn !py-0.5 text-xs" to="/eda">前往 Auto EDA</RouterLink></div>
                <p class="mt-2">或者改用「圖表」，直接挑已經產生過的圖。</p>
              </div>
            </template>
          </div>

          <div v-else-if="kind === 'chart'" class="space-y-2">
            <h3>圖表</h3>
            <div class="flex gap-2">
              <select v-model="chartDs" class="field min-w-0 flex-1" aria-label="資料集" :title="dsName(chartDs)" @change="loadCharts"><option v-for="d in ws.datasets" :key="d.id" :value="d.id">{{ d.name }}</option></select>
              <input v-model="chartQ" class="field w-32" placeholder="搜尋標題" aria-label="搜尋圖表標題" />
            </div>
            <label v-if="inv.caseId" class="flex items-center gap-1.5 text-xs text-muted"><input v-model="alsoEvidence" type="checkbox" /> 同時加入目前案件的證據（報告也能引用）</label>
            <ul class="space-y-1 text-sm">
              <li v-for="c in shownCharts" :key="c.id" class="flex items-center gap-2 rounded border border-line/60 px-2 py-1.5">
                <span class="chip shrink-0 !py-0 text-[10.5px]">{{ c.source_label }}</span>
                <span class="min-w-0 flex-1 truncate" :title="c.title">{{ c.title }}</span>
                <span v-if="c.version_number" class="num shrink-0 text-xs text-muted">v{{ c.version_number }}</span>
                <button class="btn !py-0 text-xs" @click="addChart(c.id)">加入</button></li>
            </ul>
            <div v-if="chartsLoaded && !charts.length" class="rounded border border-dashed border-line p-3 text-sm text-muted">
              這份資料還沒有圖表。到統計檢定、Auto EDA 或機器學習跑一次分析，圖表就會出現在這裡。
              <div class="mt-2 flex flex-wrap gap-2"><RouterLink class="btn !py-0.5 text-xs" to="/statistics">統計檢定</RouterLink><RouterLink class="btn !py-0.5 text-xs" to="/eda">Auto EDA</RouterLink><RouterLink class="btn !py-0.5 text-xs" to="/ml">機器學習</RouterLink></div>
            </div>
            <p v-else-if="charts.length && !shownCharts.length" class="text-sm text-muted">沒有符合「{{ chartQ }}」的圖表。</p>
          </div>

          <div v-else-if="kind === 'kpi'" class="space-y-2">
            <h3>KPI（一個數字）</h3>
            <label class="label" for="kpi-ds">資料集</label>
            <select id="kpi-ds" v-model="kpi.dataset_id" class="field w-full" :title="dsName(kpi.dataset_id)"><option v-for="d in ws.datasets" :key="d.id" :value="d.id">{{ d.name }}</option></select>
            <div class="grid grid-cols-2 gap-2">
              <div><label class="label" for="kpi-agg">計算</label>
                <select id="kpi-agg" v-model="kpi.agg" class="field w-full"><option v-for="(t, a) in AGG" :key="a" :value="a">{{ t }}</option></select></div>
              <div><label class="label" for="kpi-col">欄位</label>
                <select id="kpi-col" v-model="kpi.column" class="field w-full" :disabled="kpi.agg === 'count'"><option value="">{{ kpi.agg === 'count' ? '（計算列數）' : '選擇欄位' }}</option><option v-for="c in kpiColumns" :key="c">{{ c }}</option></select></div>
            </div>
            <p class="text-xs text-muted">每次開啟都重新計算，會套用 Dashboard 的篩選。</p>
            <button class="btn btn-primary" :disabled="!kpi.dataset_id || (kpi.agg !== 'count' && !kpi.column)" @click="add('kpi', { config: { ...kpi } })">加入 KPI</button>
          </div>

          <div v-else-if="kind === 'table'" class="space-y-2">
            <h3>SQL 表格</h3>
            <label class="label" for="tbl-ds">資料集（在 SQL 裡叫 <code>data</code>）</label>
            <select id="tbl-ds" v-model="table.dataset_id" class="field w-full" :title="dsName(table.dataset_id)"><option v-for="d in ws.datasets" :key="d.id" :value="d.id">{{ d.name }}</option></select>
            <textarea v-model="table.sql" rows="5" class="field w-full font-mono text-xs" aria-label="SQL" />
            <div class="flex flex-wrap gap-1.5 text-xs">
              <button v-for="ex in SQL_EXAMPLES" :key="ex.label" class="chip hover:border-muted" @click="table.sql = ex.sql">{{ ex.label }}</button>
            </div>
            <p class="text-xs text-muted">唯讀查詢，最多顯示 50 列；會套用 Dashboard 的篩選。</p>
            <button class="btn btn-primary" :disabled="!table.dataset_id || !table.sql.trim()" @click="add('table', { config: { ...table, limit: 50 } })">加入表格</button>
          </div>

          <div v-else-if="kind === 'text'" class="space-y-2">
            <h3>文字</h3>
            <textarea v-model="textMd" rows="5" class="field w-full" placeholder="說明、結論、注意事項（支援 **粗體**）" aria-label="文字內容" />
            <button class="btn btn-primary" :disabled="!textMd.trim()" @click="add('text', { config: { markdown: textMd } }); textMd = ''">加入文字</button>
          </div>

          <div v-else-if="kind === 'risk_summary'" class="space-y-2">
            <h3>風險摘要</h3>
            <p class="text-sm text-muted">顯示案件在六個面向（資料品質、統計有效性、資料洩漏、模型驗證、解釋與用語、可重現性）還沒處理的問題數，跟著風險中心即時更新。</p>
            <Notice v-if="!dash.case_id && !inv.caseId">這個 Dashboard 沒有連結案件。先在頂端選擇案件。</Notice>
            <button class="btn btn-primary" :disabled="!dash.case_id && !inv.caseId" @click="add('risk_summary', { config: { case_id: dash.case_id ?? inv.caseId } })">加入風險摘要</button>
          </div>
        </div>
      </aside>

      <section class="panel p-4"><h2>留言</h2><CommentThread class="mt-2" resource-type="dashboard" :resource-id="dash.id" /></section>
    </template>
  </div>
</template>
