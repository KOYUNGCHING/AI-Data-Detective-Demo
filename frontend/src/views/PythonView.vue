<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import CodeEditor from '@/components/editors/CodeEditor.vue'
import DataTable from '@/components/common/DataTable.vue'
import NeedDataset from '@/components/common/NeedDataset.vue'
import Notice from '@/components/common/Notice.vue'
import PlotChart from '@/components/charts/PlotChart.vue'
import type { PlotSpec } from '@/types'
import AddToCase from '@/components/case/AddToCase.vue'
import { useAgentDock } from '@/stores/agentDock'

interface Output { type: 'dataframe' | 'plotly' | 'text' | 'notice'; title?: string; shape?: [number, number]; columns?: { name: string; dtype: string }[]; rows?: unknown[][]; truncated?: boolean; spec?: PlotSpec; text?: string; chart_id?: string | null }
interface Staged { index: number; name: string; rows: number; columns: number; column_names: string[]; published_version_id: string | null }
interface RunResult { run_id: string; dataset_version_id: string; status: string; stdout: string; stderr: string; stdout_truncated: boolean; outputs: Output[]; error: { type: string; message: string; traceback: string[]; line?: number } | null; elapsed_ms: number; isolation: Record<string, unknown>; staged: Staged[] }
interface HistoryItem { id: string; code: string; status: string; elapsed_ms: number; staged: number; error: string | null; created_at: string }
interface Script { id: string; name: string; code: string; updated_at: string }
interface Status { mode: string; isolation: string; limits: Record<string, number>; variables: Record<string, string> }

const ws = useWorkspace()
const DRAFT_KEY = 'add.python.draft'
const EXAMPLES: { label: string; code: string }[] = [
  { label: '欄位概覽', code: "df.info()\ndf.describe(include='all').T" },
  { label: '分組統計 + 長條圖', code: "col = df.select_dtypes('object').columns[0]\nsummary = df.groupby(col).size().reset_index(name='n').sort_values('n', ascending=False)\ndisplay(px.bar(summary.head(20), x=col, y='n'), title=f'Rows by {col}')\nsummary" },
  { label: '相關矩陣熱圖', code: "corr = df.select_dtypes('number').corr()\npx.imshow(corr, text_auto='.2f', color_continuous_scale=['#e48f8f', '#2e2a3a', '#a395e8'], zmin=-1, zmax=1)" },
  { label: '自訂清理並儲存成新版本', code: "clean = df.drop_duplicates().copy()\n# 在這裡加入你的轉換…\nprint(f'{len(df)} → {len(clean)} rows')\nsave_dataframe(clean, 'cleaned')\nclean.head()" },
]

function readDraft(): string {
  try { return localStorage.getItem(DRAFT_KEY) ?? EXAMPLES[0].code } catch { return EXAMPLES[0].code }
}
const code = ref(readDraft())
watch(code, v => { try { localStorage.setItem(DRAFT_KEY, v) } catch { /* storage unavailable */ } })

const status = ref<Status | null>(null)
const sandboxDisabled = computed(() => status.value?.mode === 'disabled')
const result = ref<RunResult | null>(null)
const running = ref(false)
const err = ref<string | null>(null)
const dock = useAgentDock()
watch(() => dock.pendingCode, c => { if (c?.language === 'python') { code.value = c.code; dock.pendingCode = null } }, { immediate: true })
function askAI() {
  const e = result.value?.error
  const error = e ? `${e.message}\n${(e.traceback ?? []).slice(-15).join('\n')}` : err.value ?? undefined
  dock.ask(error ? '這段程式為什麼報錯？請幫我修正' : '幫我檢查這段程式，並說明它在做什麼', { agent: 'python', code: code.value, error })
}
const history = ref<HistoryItem[]>([])
const scripts = ref<Script[]>([])
const side = ref<'scripts' | 'history' | 'env'>('scripts')
const publishMsg = ref<string | null>(null)

onMounted(async () => {
  status.value = await api.get<Status>('/python/status')
  await loadScripts()
})
async function loadHistory() { if (ws.datasetId) history.value = await api.get<HistoryItem[]>('/python/history', { dataset_id: ws.datasetId }) }
async function loadScripts() { scripts.value = await api.get<Script[]>('/python/scripts') }
watch(() => ws.datasetId, loadHistory, { immediate: true })

const completions = computed(() => [
  ...['df', 'pd', 'np', 'px', 'go', 'display', 'save_dataframe'].map(n => ({ label: n, kind: 'table' as const, detail: status.value?.variables[n] ?? status.value?.variables[`${n}(obj)`] ?? '' })),
  ...ws.columns.map(c => ({ label: c, kind: 'column' as const, detail: 'df 欄位' })),
])

async function run() {
  if (running.value) return
  running.value = true; err.value = null; publishMsg.value = null
  try {
    result.value = await api.post<RunResult>('/python/execute', { dataset_id: ws.datasetId, version_id: ws.versionId, code: code.value })
  } catch (e) { err.value = (e as Error).message } finally { running.value = false; loadHistory() }
}

async function openRun(id: string) {
  const r = await api.get<RunResult & { code: string }>(`/python/runs/${id}`)
  code.value = r.code
  result.value = r
}

async function saveScript() {
  const name = prompt('腳本名稱（同名會覆寫）')
  if (!name) return
  await api.post('/python/scripts', { name, code: code.value, dataset_id: ws.datasetId })
  side.value = 'scripts'; await loadScripts()
}
async function deleteScript(s: Script) {
  if (!confirm(`刪除腳本「${s.name}」？`)) return
  await api.del(`/python/scripts/${s.id}`); await loadScripts()
}

async function publish(s: Staged) {
  if (!result.value) return
  if (!confirm(`將「${s.name}」（${s.rows.toLocaleString()} 列 × ${s.columns} 欄）儲存為 ${ws.dataset?.name} 的新版本，並設為使用中版本？原本的版本會保留。`)) return
  try {
    const r = await api.post<{ version: { id: string; version_number: number } }>(`/python/runs/${result.value.run_id}/publish`, { index: s.index, confirm: true })
    s.published_version_id = r.version.id
    publishMsg.value = `已建立 v${r.version.version_number} 並設為使用中版本。`
    await ws.refreshAfterChange()
  } catch (e) { err.value = (e as Error).message }
}

const fmtTime = (s: string) => new Date(s).toLocaleString('zh-TW', { hour12: false, month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })
const statusText: Record<string, string> = { completed: '完成', failed: '錯誤', timeout: '逾時', killed: '已終止' }
const versionNo = (id: string) => ws.versions.find(v => v.id === id)?.version_number ?? '?'
</script>

<template>
  <NeedDataset>
    <div class="mx-auto grid max-w-7xl gap-5 xl:grid-cols-[1fr_19rem]">
      <div class="min-w-0 space-y-4">
        <section class="panel p-4">
          <div class="mb-2 flex flex-wrap items-center gap-2 text-xs text-muted">
            <span>變數 <code class="font-mono text-evidence">df</code> 是 v{{ ws.version?.version_number }} 的副本；每次執行都從乾淨的環境開始。</span>
            <select class="field ml-auto !py-1 text-xs" aria-label="插入範例" @change="e => { const t = e.target as HTMLSelectElement; if (t.value) { code = EXAMPLES[+t.value].code; t.value = '' } }">
              <option value="">插入範例…</option>
              <option v-for="(ex, i) in EXAMPLES" :key="ex.label" :value="i">{{ ex.label }}</option>
            </select>
          </div>
          <CodeEditor v-model="code" language="python" :completions="completions" height="300px" @run="run" />
          <Notice v-if="sandboxDisabled" kind="warning" class="mt-3">
            公開展示版為避免第三方執行任意程式，已停用 Python sandbox；完整版本仍支援獨立隔離容器。
          </Notice>
          <div class="mt-3 flex flex-wrap items-center gap-2">
            <button class="btn btn-primary" :disabled="running || sandboxDisabled" @click="run">{{ running ? '執行中…' : sandboxDisabled ? '展示版已停用' : '執行（Ctrl+Enter）' }}</button>
            <button class="btn" @click="saveScript">儲存腳本</button>
            <button class="btn" title="帶著目前的程式與錯誤訊息問 Python 工程師" @click="askAI">🐍 問 AI</button>
            <AddToCase v-if="result && result.status === 'completed'" class="ml-auto" source-type="python_run" :source-id="result.run_id" default-title="Python 分析輸出" />
            <span v-if="result" class="text-xs" :class="[result.status === 'completed' ? 'text-ok' : 'text-danger', result.status === 'completed' ? '' : 'ml-auto']">
              {{ statusText[result.status] ?? result.status }} · <span class="num">{{ result.elapsed_ms.toFixed(0) }} ms</span>
            </span>
          </div>
        </section>

        <Notice v-if="err" kind="error">{{ err }}</Notice>

        <template v-if="result">
          <section v-if="result.error" class="panel border-danger/50 p-4" role="alert">
            <p class="font-mono text-[13px] text-danger">{{ result.error.message }}</p>
            <pre v-if="result.error.traceback?.length" class="mt-2 overflow-auto font-mono text-[12px] text-fg/75">{{ result.error.traceback.join('\n') }}</pre>
            <p v-if="result.error.message.includes('Sandbox:')" class="mt-2 text-xs text-muted">
              為了安全，沙箱不允許網路、子程序、讀寫工作目錄以外的檔案。請改用變數 <code class="font-mono">df</code>，或用 save_dataframe() 輸出結果。
            </p>
          </section>

          <section v-if="result.stdout || result.stderr" class="panel p-4">
            <h3 class="mb-2 text-muted">Console</h3>
            <pre class="max-h-72 overflow-auto rounded bg-ink p-3 font-mono text-[12.5px] leading-relaxed">{{ result.stdout }}<span v-if="result.stderr" class="text-evidence">{{ result.stderr }}</span></pre>
            <p v-if="result.stdout_truncated" class="mt-1 text-xs text-evidence">輸出過長，已截斷。</p>
          </section>

          <section v-for="(o, i) in result.outputs" :key="i" class="panel p-4">
            <p v-if="o.title" class="mb-2 font-medium">{{ o.title }}</p>
            <template v-if="o.type === 'dataframe'">
              <p class="mb-2 text-xs text-muted"><span class="num">{{ o.shape?.[0].toLocaleString() }} × {{ o.shape?.[1] }}</span><span v-if="o.truncated">，只顯示前 {{ o.rows?.length }} 列</span></p>
              <DataTable :columns="o.columns ?? []" :rows="o.rows ?? []" max-height="360px" />
            </template>
            <PlotChart v-else-if="o.type === 'plotly' && o.spec" :spec="o.spec" :caption="`來源：Python 執行 ${result.run_id} · 版本 v${versionNo(result.dataset_version_id)}${o.chart_id ? ` · 圖表 ${o.chart_id}` : ''}`" />
            <pre v-else class="overflow-auto font-mono text-[12.5px]" :class="o.type === 'notice' ? 'text-evidence' : ''">{{ o.text }}</pre>
          </section>

          <section v-if="result.staged.length" class="panel p-4">
            <h2>待儲存的資料</h2>
            <p class="mt-1 text-xs text-muted">save_dataframe() 只是暫存；按下儲存才會成為新的資料集版本。</p>
            <ul class="mt-3 space-y-2">
              <li v-for="s in result.staged" :key="s.index" class="flex flex-wrap items-center gap-3 rounded border border-line p-3">
                <span class="font-mono">{{ s.name }}</span>
                <span class="num text-xs text-muted">{{ s.rows.toLocaleString() }} 列 × {{ s.columns }} 欄</span>
                <span class="hidden max-w-sm truncate font-mono text-xs text-muted md:inline">{{ s.column_names.join(', ') }}</span>
                <span v-if="s.published_version_id" class="ml-auto text-xs text-ok">已儲存為 v{{ versionNo(s.published_version_id) }}</span>
                <button v-else class="btn btn-primary ml-auto" @click="publish(s)">儲存為新版本</button>
              </li>
            </ul>
            <Notice v-if="publishMsg" kind="ok" class="mt-3">{{ publishMsg }}</Notice>
          </section>

          <p v-if="result.status === 'completed' && !result.outputs.length && !result.stdout && !result.staged.length" class="text-sm text-muted">
            執行完成，沒有輸出。最後一行是運算式時會自動顯示結果，或使用 print()、display()。
          </p>
        </template>
      </div>

      <aside class="panel h-fit p-4">
        <div class="flex gap-1" role="tablist">
          <button v-for="t in [['scripts', '腳本'], ['history', '歷史'], ['env', '環境']] as const" :key="t[0]" role="tab" :aria-selected="side === t[0]"
                  class="chip" :class="side === t[0] ? '!border-evidence !text-evidence' : ''" @click="side = t[0]">{{ t[1] }}</button>
        </div>

        <ul v-if="side === 'scripts'" class="mt-3 space-y-2">
          <li v-for="s in scripts" :key="s.id" class="group rounded border border-line/60 p-2 hover:border-muted">
            <div class="flex items-baseline gap-2">
              <button class="truncate text-left font-medium hover:text-evidence" @click="code = s.code">{{ s.name }}</button>
              <button class="ml-auto text-xs text-muted hover:text-danger" :aria-label="`刪除 ${s.name}`" @click="deleteScript(s)">刪除</button>
            </div>
            <p class="max-h-[2.8rem] overflow-hidden whitespace-pre font-mono text-[11.5px] leading-snug text-muted">{{ s.code }}</p>
          </li>
          <li v-if="!scripts.length" class="text-sm text-muted">還沒有儲存的腳本。</li>
        </ul>

        <ul v-else-if="side === 'history'" class="mt-3 max-h-[36rem] space-y-2 overflow-auto">
          <li v-for="h in history" :key="h.id">
            <button class="w-full rounded border border-line/60 p-2 text-left hover:border-muted" @click="openRun(h.id)">
              <span class="block max-h-[4.2rem] overflow-hidden whitespace-pre font-mono text-[11.5px] leading-snug text-fg/85">{{ h.code }}</span>
              <span class="mt-1 block text-[11px]" :class="h.status === 'completed' ? 'text-muted' : 'text-danger'">
                {{ statusText[h.status] ?? h.status }} · {{ fmtTime(h.created_at) }}<template v-if="h.staged"> · 暫存 {{ h.staged }}</template>
              </span>
            </button>
          </li>
          <li v-if="!history.length" class="text-sm text-muted">尚無執行紀錄。</li>
        </ul>

        <div v-else-if="status" class="mt-3 space-y-3 text-sm">
          <dl class="space-y-1.5">
            <div v-for="(desc, name) in status.variables" :key="name"><dt class="font-mono text-[12.5px] text-evidence">{{ name }}</dt><dd class="text-xs text-muted">{{ desc }}</dd></div>
          </dl>
          <div class="border-t border-line pt-3 text-xs text-muted">
            <p>時間上限 <span class="num text-fg">{{ status.limits.timeout_s }}s</span> · 記憶體 <span class="num text-fg">{{ status.limits.memory_mb }} MB</span></p>
            <p class="mt-1">表格最多顯示 {{ status.limits.max_rows_displayed }} 列，每次最多 {{ status.limits.max_outputs }} 個輸出。</p>
            <p class="mt-2">隔離方式：{{ status.mode === 'remote' ? '獨立容器（無網路、唯讀檔案系統、非 root）' : status.mode === 'local' ? '本機子程序（記憶體／CPU／時間上限、網路隔離＋程式層防護），適合單人本機使用' : '已停用' }}</p>
          </div>
          <div v-if="result?.isolation" class="border-t border-line pt-3 text-xs text-muted">
            上次執行：網路隔離 <span :class="result.isolation.network_namespace ? 'text-ok' : 'text-evidence'">{{ result.isolation.network_namespace ? '已啟用' : '僅程式層攔截' }}</span>
          </div>
        </div>
      </aside>
    </div>
  </NeedDataset>
</template>
