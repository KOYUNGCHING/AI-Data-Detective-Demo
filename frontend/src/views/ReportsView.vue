<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '@/services/api'
import { useInvestigation } from '@/stores/investigation'
import type { Evidence, Report, ReportSection } from '@/types/investigation'
import Notice from '@/components/common/Notice.vue'
import CommentThread from '@/components/collab/CommentThread.vue'

const route = useRoute()
const router = useRouter()
const inv = useInvestigation()
const reports = ref<Report[]>([])
const report = ref<Report | null>(null)
const sections = ref<ReportSection[]>([])
const title = ref('')
const evidence = ref<Evidence[]>([])
interface ReportTemplate { id: string; name: string; description: string; built_in: boolean; sections?: ReportSection[] }
interface DashboardOption { id: string; title: string; description: string; updated_at: string }
interface ReportCheck { ready: boolean; issues: { code: string; message: string; level: 'error' | 'warning' }[]; summary: Record<string, number> }
interface Delivery { revision: number; pdf_artifact: { size: number }; html_artifact: { size: number }; checksum: string; created_at: string }
const templates = ref<ReportTemplate[]>([])
const dashboards = ref<DashboardOption[]>([])
const creating = ref(false)
const newTemplate = ref('full')
const newDashboards = ref<string[]>([])
const previewHtml = ref('')
const err = ref<string | null>(null)
const busy = ref(false)
const dirty = ref(false)
const check = ref<ReportCheck | null>(null)
const deliveries = ref<Delivery[]>([])
const templateEditor = ref(false)
const customTemplate = ref({ name: '', description: '' })

async function loadList() {
  if (!inv.caseId) { reports.value = []; return }
  const [rs, ev, ds, ts] = await Promise.all([
    api.get<Report[]>('/reports', { case_id: inv.caseId }),
    api.get<Evidence[]>(`/cases/${inv.caseId}/evidence`),
    api.get<DashboardOption[]>('/dashboards', { case_id: inv.caseId }),
    templates.value.length ? Promise.resolve(templates.value) : api.get<ReportTemplate[]>('/report-templates'),
  ])
  reports.value = rs; evidence.value = ev; dashboards.value = ds; templates.value = ts
  const requestedDashboard = typeof route.query.dashboard === 'string' ? route.query.dashboard : ''
  if (requestedDashboard && dashboards.value.some(d => d.id === requestedDashboard)) {
    newDashboards.value = [requestedDashboard]
    creating.value = true
  }
  const want = typeof route.query.report === 'string' ? route.query.report : reports.value[0]?.id
  if (want) await open(want)
  else report.value = null
}
watch(() => inv.caseId, loadList, { immediate: true })

async function open(id: string) {
  err.value = null
  try {
    report.value = await api.get<Report>(`/reports/${id}`)
    sections.value = report.value.sections.map(s => ({ ...s }))
    title.value = report.value.title
    dirty.value = false
    check.value = null
    if (route.query.report !== id) router.replace({ query: { report: id } })
    await preview()
    deliveries.value = await api.get(`/reports/${id}/revisions`)
  } catch (e) { err.value = (e as Error).message }
}
async function create() {
  try {
    const r = await api.post<Report>('/reports', { case_id: inv.caseId, template_id: newTemplate.value, dashboard_ids: newDashboards.value })
    await loadList(); await open(r.id); creating.value = false; newDashboards.value = []
  } catch (e) { err.value = (e as Error).message }
}
async function save() {
  if (!report.value) return
  busy.value = true; err.value = null
  try {
    report.value = await api.patch<Report>(`/reports/${report.value.id}`, { revision: report.value.revision, title: title.value,
      sections: sections.value.map((s, i) => ({ ...s, position: i })) })
    sections.value = report.value.sections.map(s => ({ ...s }))
    dirty.value = false
    await preview()
  } catch (e) { err.value = (e as Error).message } finally { busy.value = false }
}
async function preview() {
  if (!report.value) return
  try { previewHtml.value = (await api.get<{ html: string }>(`/reports/${report.value.id}/preview`)).html } catch (e) { err.value = (e as Error).message }
}
async function render() {
  if (!report.value) return
  if (dirty.value) await save()
  busy.value = true
  try { report.value = await api.post<Report>(`/reports/${report.value.id}/render`); await inv.loadCurrent() } catch (e) { err.value = (e as Error).message } finally { busy.value = false }
}
async function runCheck() {
  if (!report.value) return null
  try { check.value = await api.get<ReportCheck>(`/reports/${report.value.id}/check`); return check.value } catch (e) { err.value = (e as Error).message; return null }
}
async function publish() {
  if (!report.value) return
  if (dirty.value) await save()
  const result = await runCheck()
  if (!result?.ready) return
  busy.value = true
  try {
    const out = await api.post<{ report: Report; delivery: Delivery }>(`/reports/${report.value.id}/publish`, { revision: report.value.revision, lock: true })
    report.value = out.report; deliveries.value = [out.delivery, ...deliveries.value]; await inv.loadCurrent()
  } catch (e) { err.value = (e as Error).message } finally { busy.value = false }
}
async function unlock() {
  if (!report.value || !confirm('解除鎖定會建立新的草稿修訂；已發布的舊修訂與 PDF 不會改變。確定？')) return
  try { report.value = await api.post<Report>(`/reports/${report.value.id}/unlock`); sections.value = report.value.sections.map(s => ({ ...s })); check.value = null } catch (e) { err.value = (e as Error).message }
}
async function saveTemplate() {
  if (!customTemplate.value.name.trim()) return
  try {
    const made = await api.post<ReportTemplate>('/report-templates', { ...customTemplate.value, sections: sections.value })
    templates.value.push(made); newTemplate.value = made.id; customTemplate.value = { name: '', description: '' }; templateEditor.value = false
  } catch (e) { err.value = (e as Error).message }
}
async function deleteTemplate(t: ReportTemplate) {
  if (t.built_in || !confirm(`刪除自訂範本「${t.name}」？既有報告不受影響。`)) return
  try { await api.del(`/report-templates/${t.id}`); templates.value = templates.value.filter(x => x.id !== t.id); if (newTemplate.value === t.id) newTemplate.value = 'full' } catch (e) { err.value = (e as Error).message }
}
async function remove() {
  if (!report.value || !confirm('刪除這份報告？（證據與案件不受影響）')) return
  await api.del(`/reports/${report.value.id}`); router.replace({ query: {} }); report.value = null; await loadList()
}
function move(i: number, d: -1 | 1) {
  const j = i + d
  if (j < 0 || j >= sections.value.length) return
  const arr = sections.value
  ;[arr[i], arr[j]] = [arr[j], arr[i]]
  dirty.value = true
}
function toggleEvidence(s: ReportSection, id: string) {
  const cur = s.evidence_ids ?? []
  s.evidence_ids = cur.includes(id) ? cur.filter(x => x !== id) : [...cur, id]
  dirty.value = true
}
function toggleDashboard(s: ReportSection, id: string) {
  const cur = s.dashboard_ids ?? []
  s.dashboard_ids = cur.includes(id) ? cur.filter(x => x !== id) : [...cur, id]
  dirty.value = true
}
const required = computed(() => new Set(report.value?.required_sections ?? []))
const locked = computed(() => Boolean(report.value?.locked_at))
const htmlUrl = computed(() => report.value ? api.url(`/reports/${report.value.id}/html`) : '')
const downloadUrl = computed(() => report.value ? api.url(`/reports/${report.value.id}/html`, { download: true }) : '')
const deliveryUrl = (d: Delivery, kind: 'html' | 'pdf') => report.value ? api.url(`/reports/${report.value.id}/revisions/${d.revision}/${kind}`, { download: true }) : ''
const EVIDENCE_SECTIONS = new Set(['data_quality', 'evidence', 'statistical_findings', 'model_xai'])
</script>

<template>
  <div class="mx-auto max-w-7xl space-y-4">
    <Notice v-if="!inv.caseId">先在「案件」選擇一個案件，報告會整理它的問題、證據、風險與重現資訊。</Notice>
    <template v-else>
      <Notice v-if="err" kind="error">{{ err }}</Notice>
      <div class="flex flex-wrap items-center gap-2">
        <label class="text-xs text-muted" for="rp-sel">報告</label>
        <select id="rp-sel" class="field w-72" :value="report?.id ?? ''" @change="open(($event.target as HTMLSelectElement).value)">
          <option v-if="!reports.length" value="">（尚無報告）</option>
          <option v-for="r in reports" :key="r.id" :value="r.id">{{ r.title }}（{{ r.status === 'locked' ? '已發布鎖定' : r.status === 'rendered' ? '已產生' : '草稿' }}）</option>
        </select>
        <button class="btn" data-tour="report-new" @click="creating = !creating">新報告</button>
        <template v-if="report">
          <button class="btn" :disabled="busy || !dirty || locked" @click="save">儲存{{ dirty ? '*' : '' }}</button>
          <button class="btn" :disabled="busy || locked" @click="runCheck">發布前檢查</button>
          <button class="btn btn-primary" data-tour="report-publish" :disabled="busy || locked" @click="publish">正式發布 PDF 並鎖定</button>
          <button v-if="locked" class="btn" @click="unlock">解除鎖定並建立新修訂</button>
          <button class="btn" data-tour="report-render" :disabled="busy || locked" @click="render">僅產生 HTML</button>
          <a v-if="report.artifact" class="btn" data-tour="report-open" :href="htmlUrl" target="_blank" rel="noopener">開啟／列印成 PDF</a>
          <a v-if="report.artifact" class="btn" :href="downloadUrl">下載 HTML</a>
          <button class="btn btn-danger ml-auto" @click="remove">刪除</button>
        </template>
      </div>
      <section v-if="creating" class="panel space-y-3 p-4" aria-label="建立報告">
        <div class="flex items-center"><div><h2>選擇報告範本</h2><p class="mt-1 text-xs text-muted">建立後仍可調整章節、證據與 Dashboard。</p></div><button class="btn ml-auto" @click="creating = false">取消</button></div>
        <div class="grid gap-2 md:grid-cols-2 xl:grid-cols-4">
          <label v-for="t in templates" :key="t.id" class="cursor-pointer rounded border p-3" :class="newTemplate === t.id ? 'border-evidence bg-evidence-soft' : 'border-line'">
            <span class="flex items-center gap-2 font-medium"><input v-model="newTemplate" type="radio" :value="t.id" /> {{ t.name }}</span>
            <span class="mt-1 block text-xs text-muted">{{ t.description }}</span>
            <button v-if="!t.built_in" type="button" class="mt-2 text-xs text-danger" @click.prevent="deleteTemplate(t)">刪除自訂範本</button>
          </label>
        </div>
        <div role="group" aria-label="一併加入同案件的 Dashboard">
          <p class="label">一併加入同案件的 Dashboard</p>
          <div v-if="dashboards.length" class="flex flex-wrap gap-2">
            <label v-for="d in dashboards" :key="d.id" class="chip cursor-pointer"><input v-model="newDashboards" type="checkbox" :value="d.id" /> {{ d.title }}</label>
          </div>
          <p v-else class="text-xs text-muted">目前案件還沒有 Dashboard；可以先建立報告，之後再加入。</p>
        </div>
        <button class="btn btn-primary" :disabled="busy" @click="create">建立報告</button>
      </section>
      <Notice v-if="report?.locked_at" kind="ok">這份報告 r{{ report.published_revision }} 已正式發布並鎖定；畫面中的 HTML、PDF、Dashboard 元件資料與證據快照都不會再改變。</Notice>
      <section v-if="check" class="panel p-4" aria-label="發布前完整性檢查">
        <h2>發布前完整性檢查：<span :class="check.ready ? 'text-ok' : 'text-danger'">{{ check.ready ? '通過' : '未通過' }}</span></h2>
        <p v-if="!check.issues.length" class="mt-1 text-sm text-ok">結論、證據、版本與重大風險皆符合發布條件。</p>
        <ul v-else class="mt-2 space-y-1 text-sm"><li v-for="i in check.issues" :key="i.code" :class="i.level === 'error' ? 'text-danger' : 'text-evidence'">{{ i.level === 'error' ? '✕' : '⚠' }} {{ i.message }}</li></ul>
      </section>
      <p v-if="report" class="text-xs text-muted">修訂 r{{ report.revision }} · {{ report.status === 'locked' ? `正式發布並鎖定於 ${new Date(report.locked_at!).toLocaleString('zh-TW', { hour12: false })}` : report.status === 'rendered' ? `已產生 ${new Date(report.rendered_at!).toLocaleString('zh-TW', { hour12: false })}（${((report.artifact?.size ?? 0) / 1e6).toFixed(1)} MB，含離線圖表程式庫）` : '草稿：編輯後需要重新產生' }}</p>

      <div v-if="report" class="grid gap-4 xl:grid-cols-[26rem_1fr]">
        <section class="panel space-y-3 p-4" data-tour="report-sections">
          <div><label class="label" for="rp-title">報告標題</label><input id="rp-title" v-model="title" class="field w-full" :disabled="locked" @input="dirty = true" /></div>
          <div class="flex flex-wrap gap-2"><button class="btn !py-1 text-xs" :disabled="locked" @click="templateEditor = !templateEditor">儲存目前章節為自訂範本</button></div>
          <form v-if="templateEditor" class="space-y-2 rounded border border-line p-3" @submit.prevent="saveTemplate">
            <div><label class="label" for="tpl-name">範本名稱</label><input id="tpl-name" v-model="customTemplate.name" class="field w-full" required maxlength="200" /></div>
            <div><label class="label" for="tpl-desc">用途說明</label><textarea id="tpl-desc" v-model="customTemplate.description" class="field w-full" rows="2" maxlength="2000" /></div>
            <p class="text-xs text-muted">會保存目前的章節順序、顯示狀態與自訂文字；必要的風險與重現章節仍不能關閉。</p>
            <button class="btn btn-primary !py-1 text-xs">儲存範本</button>
          </form>
          <div v-for="(s, i) in sections" :key="s.key" class="rounded border border-line/70 p-3">
            <div class="flex items-center gap-2">
              <input :id="`vis-${s.key}`" v-model="s.visible" type="checkbox" :disabled="required.has(s.key) || locked" @change="dirty = true" />
              <label :for="`vis-${s.key}`" class="min-w-0 flex-1 truncate text-sm font-medium">{{ i + 1 }}. {{ s.title }}</label>
              <span v-if="required.has(s.key)" class="chip" title="報告必須說明風險、限制與重現方式">必要</span>
              <button class="text-xs text-muted" :disabled="locked" :aria-label="`${s.title} 上移`" @click="move(i, -1)">↑</button>
              <button class="text-xs text-muted" :disabled="locked" :aria-label="`${s.title} 下移`" @click="move(i, 1)">↓</button>
            </div>
            <details class="mt-2">
              <summary class="cursor-pointer text-xs text-muted">編輯文字{{ EVIDENCE_SECTIONS.has(s.key) ? '與證據' : '' }}</summary>
              <textarea v-model="s.text" rows="3" class="field mt-2 w-full text-sm" :disabled="locked" placeholder="補充說明（支援 - 清單、**粗體**、`程式碼`）" @input="dirty = true" />
              <div v-if="EVIDENCE_SECTIONS.has(s.key)" class="mt-2 text-xs">
                <label class="mr-3"><input type="radio" :checked="s.evidence_ids === null" @change="s.evidence_ids = null; dirty = true" /> 自動（依類型）</label>
                <label><input type="radio" :checked="s.evidence_ids !== null" @change="s.evidence_ids = []; dirty = true" /> 自選</label>
                <ul v-if="s.evidence_ids !== null" class="mt-1 max-h-40 overflow-auto">
                  <li v-for="e in evidence" :key="e.id"><label><input type="checkbox" :checked="s.evidence_ids.includes(e.id)" @change="toggleEvidence(s, e.id)" /> {{ e.title }}</label></li>
                </ul>
              </div>
              <div v-if="s.key === 'dashboards'" class="mt-2 space-y-1 text-xs">
                <p class="text-muted">報告預覽會重新計算即時元件；圖表與證據仍保留建立時的資料版本。</p>
                <label v-for="d in dashboards" :key="d.id" class="flex items-center gap-1.5"><input type="checkbox" :checked="s.dashboard_ids.includes(d.id)" @change="toggleDashboard(s, d.id)" /> {{ d.title }}</label>
                <p v-if="!dashboards.length" class="text-muted">目前案件還沒有 Dashboard。到 Dashboard 頁建立後即可加入。</p>
              </div>
            </details>
          </div>
        </section>
        <section class="panel min-w-0 overflow-hidden p-0" data-tour="report-preview">
          <div class="flex items-center border-b border-line px-4 py-2 text-xs text-muted"><span class="mr-auto">預覽（數字來自加入證據時的快照）</span><button class="hover:text-fg" @click="preview">重新整理</button></div>
          <iframe :srcdoc="previewHtml" title="報告預覽" class="h-[78vh] w-full bg-white" sandbox="allow-scripts allow-modals" />
        </section>
      </div>
      <section v-if="report && deliveries.length" class="panel p-4">
        <h2>正式交付修訂</h2>
        <ul class="mt-2 space-y-2 text-sm"><li v-for="d in deliveries" :key="d.revision" class="flex flex-wrap items-center gap-2 rounded border border-line p-2">
          <strong>r{{ d.revision }}</strong><span class="text-xs text-muted">{{ new Date(d.created_at).toLocaleString('zh-TW', { hour12: false }) }} · {{ d.checksum.slice(0, 20) }}…</span>
          <a class="btn ml-auto !py-0.5 text-xs" :href="deliveryUrl(d, 'html')">下載封存 HTML</a><a class="btn btn-primary !py-0.5 text-xs" :href="deliveryUrl(d, 'pdf')">下載正式 PDF</a>
        </li></ul>
      </section>
      <section v-if="report" class="panel p-4"><h2>審閱留言</h2><CommentThread class="mt-2" resource-type="report" :resource-id="report.id" /></section>
    </template>
  </div>
</template>
