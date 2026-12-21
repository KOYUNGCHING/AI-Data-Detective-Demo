<script setup lang="ts">
// Phase 5 — record the steps behind a data version, then re-run them on another dataset after a schema check.
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import { useAuth } from '@/stores/auth'
import Notice from '@/components/common/Notice.vue'

interface Step { kind: string; label: string }
interface Run { id: string; status: string; dataset_id: string; results: Record<string, any>[]; created_at: string; output_version_id: string | null; error: string | null; retry_of_run_id?: string | null; job_id?: string | null; job?: { progress: number; stage: string | null } }
interface WF { id: string; name: string; description: string; source_dataset_id: string; steps: Step[]; input_schema: { name: string; dtype: string }[]; runs: Run[]; created_at: string }
const ws = useWorkspace()
const auth = useAuth()
const list = ref<WF[]>([])
const wf = ref<WF | null>(null)
const err = ref<string | null>(null)
const rec = ref({ name: '', include: ['cleaning', 'feature_set', 'statistic', 'eda', 'sql', 'experiment'] })
const target = ref('')
const check = ref<Record<string, any> | null>(null)
const mapping = ref<Record<string, string>>({})
const confirm = ref(false)
const skipExp = ref(true)
let timer: number | undefined
onMounted(load)
onBeforeUnmount(() => clearInterval(timer))

async function load() { list.value = await api.get('/workflows'); if (!wf.value && list.value[0]) await open(list.value[0].id) }
async function open(id: string) {
  wf.value = await api.get<WF>(`/workflows/${id}`); check.value = null; mapping.value = {}; confirm.value = false
  clearInterval(timer)
  if (wf.value.runs.some(r => ['queued', 'running'].includes(r.status))) timer = window.setInterval(() => open(id), 1500)
}
async function record() {
  err.value = null
  try {
    const w = await api.post<WF>('/workflows', { dataset_id: ws.datasetId, version_id: ws.versionId, name: rec.value.name || `${ws.dataset?.name ?? ''} 流程`, include: rec.value.include })
    rec.value.name = ''; await load(); await open(w.id)
  } catch (e) { err.value = (e as Error).message }
}
async function validate() {
  if (!wf.value || !target.value) return
  err.value = null
  try {
    check.value = await api.post(`/workflows/${wf.value.id}/validate`, { dataset_id: target.value, mapping: mapping.value })
    for (const [k, v] of Object.entries(check.value!.suggested_mapping as Record<string, string>)) if (!mapping.value[k]) mapping.value[k] = v
  } catch (e) { err.value = (e as Error).message }
}
async function run() {
  if (!wf.value) return
  err.value = null
  try { await api.post(`/workflows/${wf.value.id}/runs`, { dataset_id: target.value, mapping: mapping.value, confirm: true, skip_experiments: skipExp.value }); confirm.value = false; await open(wf.value.id) }
  catch (e) { err.value = (e as Error).message }
}
async function stop(r: Run) {
  if (!window.confirm('停止後會保留已完成的步驟，但不再執行後續步驟。確定停止？')) return
  try { await api.post(`/workflow-runs/${r.id}/stop`); await open(wf.value!.id) } catch (e) { err.value = (e as Error).message }
}
async function retry(r: Run) {
  try { await api.post(`/workflow-runs/${r.id}/retry`, { confirm: true }); await open(wf.value!.id) } catch (e) { err.value = (e as Error).message }
}
async function remove() { if (wf.value && window.confirm(`刪除流程「${wf.value.name}」？（已建立的資料版本與結果不受影響）`)) { await api.del(`/workflows/${wf.value.id}`); wf.value = null; await load() } }
const targetCols = computed(() => ws.datasets.find(d => d.id === target.value)?.active_version?.schema?.map(c => c.name) ?? [])
const KIND: Record<string, string> = { cleaning: '清理', python: 'Python 清理', feature_set: 'Feature Set', statistic: '統計', eda: 'EDA', sql: 'SQL', experiment: '實驗', note: '提醒' }
const dsName = (id: string) => ws.datasets.find(d => d.id === id)?.name ?? id
</script>

<template>
  <div class="mx-auto grid max-w-6xl gap-5 lg:grid-cols-[20rem_1fr]">
    <section class="space-y-4">
      <div class="panel p-4">
        <h2>記錄新流程</h2>
        <p class="mt-1 text-xs text-muted">從目前選擇的資料版本（{{ ws.dataset?.name ?? '未選擇' }} v{{ ws.version?.version_number ?? '?' }}）往回記錄：產生它的清理步驟、在它上面做的統計／EDA、已儲存的 SQL 與完成的實驗設定。</p>
        <input v-model="rec.name" class="field mt-3 w-full" placeholder="流程名稱" aria-label="流程名稱" />
        <div class="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs">
          <label v-for="k in ['cleaning', 'feature_set', 'statistic', 'eda', 'sql', 'experiment']" :key="k"><input v-model="rec.include" type="checkbox" :value="k" /> {{ KIND[k] }}</label>
        </div>
        <button class="btn btn-primary mt-3 w-full justify-center" :disabled="!ws.versionId || !auth.can('analyst')" @click="record">記錄</button>
      </div>
      <div class="panel p-4">
        <h2>流程</h2>
        <ul class="mt-2 space-y-1 text-sm">
          <li v-for="w in list" :key="w.id"><button class="w-full rounded px-2 py-1 text-left hover:bg-raised" :class="wf?.id === w.id ? 'bg-raised' : ''" @click="open(w.id)">{{ w.name }} <span class="text-xs text-muted">{{ w.steps.length }} 步</span></button></li>
        </ul>
        <p v-if="!list.length" class="text-sm text-muted">還沒有流程。</p>
      </div>
    </section>

    <section v-if="wf" class="space-y-4">
      <Notice v-if="err" kind="error">{{ err }}</Notice>
      <div class="panel p-5">
        <div class="flex items-baseline gap-2"><h2 class="mr-auto">{{ wf.name }}</h2><button v-if="auth.can('analyst')" class="btn btn-danger !py-0.5 text-xs" @click="remove">刪除</button></div>
        <p class="text-xs text-muted">來源：{{ dsName(wf.source_dataset_id) }} · 需要的輸入欄位 {{ wf.input_schema.length }} 個</p>
        <ol class="mt-3 space-y-1 text-sm">
          <li v-for="(s, i) in wf.steps" :key="i" class="flex gap-2"><span class="num w-6 text-muted">{{ i + 1 }}</span><span class="chip">{{ KIND[s.kind] ?? s.kind }}</span><span>{{ s.label }}</span></li>
        </ol>
      </div>

      <div class="panel p-5">
        <h2>在另一份資料上重跑</h2>
        <div class="mt-3 flex flex-wrap items-end gap-2">
          <div><label class="label" for="wf-t">目標資料集</label>
            <select id="wf-t" v-model="target" class="field w-64" @change="check = null; mapping = {}"><option value="" disabled>選擇</option><option v-for="d in ws.datasets" :key="d.id" :value="d.id">{{ d.name }}</option></select></div>
          <button class="btn" :disabled="!target" @click="validate">比對欄位</button>
        </div>
        <template v-if="check">
          <Notice :kind="check.ok ? 'ok' : 'warning'" class="mt-3">{{ check.ok ? '欄位比對通過，可以預覽並執行。' : `缺少 ${check.blocking_columns.length} 個必要欄位，請先對應或停止。` }}</Notice>
          <table v-if="check.missing.length" class="mt-3 w-full text-sm">
            <thead class="text-left text-xs text-muted"><tr><th class="font-normal">原本的欄位</th><th class="font-normal">必要</th><th class="font-normal">對應到新資料的</th></tr></thead>
            <tbody><tr v-for="m in check.missing" :key="m.column" class="border-t border-line/50">
              <td class="py-1 font-mono text-xs">{{ m.column }}</td><td>{{ m.required ? '是' : '否' }}</td>
              <td><select v-model="mapping[m.column]" class="field w-48 !py-0.5 text-xs" :aria-label="`${m.column} 對應`"><option value="">（不對應）</option><option v-for="c in targetCols" :key="c" :value="c">{{ c }}</option></select></td></tr></tbody>
          </table>
          <p v-if="check.added.length" class="mt-2 text-xs text-muted">新資料多出的欄位：{{ check.added.join('、') }}</p>
          <p v-for="c in check.type_changed" :key="c.column" class="text-xs text-evidence">⚠ {{ c.column }} 型態從 {{ c.was }} 變成 {{ c.now }}，結果可能不同。</p>
          <button v-if="check.missing.length" class="btn mt-2 !py-0.5 text-xs" @click="validate">用這個對應重新比對</button>
          <h3 class="mt-4">預覽：會建立什麼</h3>
          <ol class="mt-1 space-y-0.5 text-sm"><li v-for="p in check.preview" :key="p.step">{{ p.step }}. {{ p.label }} → <span class="text-muted">{{ p.creates }}</span></li></ol>
          <div class="mt-3 flex flex-wrap items-center gap-3 text-sm">
            <label><input v-model="skipExp" type="checkbox" /> 不重新訓練實驗</label>
            <label><input v-model="confirm" type="checkbox" /> 我確認要在目標資料集建立新版本與分析紀錄（原始資料不會被改）</label>
            <button class="btn btn-primary" :disabled="!check.ok || !confirm || !auth.can('analyst')" @click="run">執行</button>
          </div>
        </template>
      </div>

      <div v-if="wf.runs.length" class="panel p-5">
        <h2>執行紀錄</h2>
        <div v-for="r in wf.runs" :key="r.id" class="mt-3 rounded border border-line/60 p-3 text-sm">
          <p><span class="chip" :class="r.status === 'completed' ? '!border-ok text-ok' : r.status === 'failed' ? '!border-danger text-danger' : ''">{{ r.status }}</span>
            {{ dsName(r.dataset_id) }} · {{ new Date(r.created_at).toLocaleString('zh-TW', { hour12: false }) }}<span v-if="r.job && ['queued', 'running'].includes(r.status)"> · {{ ((r.job.progress ?? 0) * 100).toFixed(0) }}%</span></p>
          <p v-if="r.retry_of_run_id" class="mt-1 text-xs text-muted">從失敗執行 {{ r.retry_of_run_id }} 的步驟續跑</p>
          <p v-if="r.error" class="text-danger">{{ r.error }}</p>
          <div class="mt-2 flex gap-2"><button v-if="['queued', 'running'].includes(r.status)" class="btn btn-danger !py-0.5 text-xs" @click="stop(r)">停止後續步驟</button><button v-if="r.status === 'failed' && r.results.some(x => x.status === 'failed')" class="btn !py-0.5 text-xs" @click="retry(r)">重試失敗步驟</button></div>
          <ul class="mt-2 space-y-1 text-xs text-muted"><li v-for="x in r.results" :key="x.step" class="rounded bg-raised/50 p-2">
            <p><strong>{{ x.step }}. {{ x.label }}</strong> — {{ x.status }}<span v-if="x.error">：{{ x.error }}</span><span v-if="x.p_value !== undefined && x.p_value !== null"> · p = {{ Number(x.p_value).toPrecision(3) }}</span><span v-if="x.rows !== undefined"> · {{ x.rows }} 列</span></p>
            <p v-if="x.input_version_id" class="font-mono text-[11px]">輸入 {{ x.input_version_id }} → 輸出 {{ x.output_version_id }}</p>
            <details v-if="x.parameters && Object.keys(x.parameters).length"><summary class="cursor-pointer">參數與產物 lineage</summary><pre class="mt-1 max-h-48 overflow-auto whitespace-pre-wrap">{{ JSON.stringify({ parameters: x.parameters, output_refs: x.output_refs }, null, 2) }}</pre></details>
          </li></ul>
        </div>
      </div>
    </section>
    <p v-else class="text-muted">選一個資料版本按「記錄」，或從左側選擇流程。</p>
  </div>
</template>
