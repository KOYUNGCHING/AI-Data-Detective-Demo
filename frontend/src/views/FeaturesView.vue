<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api, ApiError } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import DataTable from '@/components/common/DataTable.vue'
import NeedDataset from '@/components/common/NeedDataset.vue'
import Notice from '@/components/common/Notice.vue'
import AddToCase from '@/components/case/AddToCase.vue'

interface TransformInfo {
  name: string; label: string; category: string; stateful: boolean
  n_columns: number | [number, number]; column_kind: string; params: Record<string, string>; description: string
}
interface Spec { transform: string; columns: string[]; params: Record<string, any>; name?: string; rationale?: string }
interface Warning { code: string; severity: 'error' | 'warning' | 'info'; message: string; feature?: string }
interface Proposal extends Spec { label: string; stateful: boolean; rationale: string; leakage_risk: string; score?: number | null }
interface FeatureSet {
  id: string; name: string; version: number; description: string | null; specs: Spec[]; output_columns: string[]; source_columns: string[]
  target: string | null; stateful: boolean; status: string; created_by: string; created_at: string; materialized_version_id: string | null
  base_version_id: string; validation: { warnings: Warning[] }
}

const ws = useWorkspace()
const CATEGORIES: Record<string, string> = {
  numeric: '數值', interaction: '欄位組合', categorical: '類別', datetime: '日期', aggregate: '分組聚合', time_series: '時間序列',
}
const PARTS = ['year', 'quarter', 'month', 'day', 'dayofweek', 'is_weekend', 'hour']
const PART_LABEL: Record<string, string> = { year: '年', quarter: '季', month: '月', day: '日', dayofweek: '星期幾', is_weekend: '週末', hour: '小時' }

const catalog = ref<TransformInfo[]>([])
const transform = ref('ratio')
const cols = ref<string[]>(['', ''])
const params = ref<Record<string, any>>({})
const featName = ref('')
const specs = ref<Spec[]>([])
const target = ref('')
const preview = ref<Record<string, any> | null>(null)
const proposals = ref<Proposal[]>([])
const sets = ref<FeatureSet[]>([])
const setName = ref('')
const setDesc = ref('')
const materialize = ref(false)
const err = ref<string | null>(null)
const ok = ref<string | null>(null)
const busy = ref(false)
const expanded = ref<string | null>(null)

onMounted(async () => { catalog.value = await api.get<TransformInfo[]>('/features/catalog') })
const info = computed(() => catalog.value.find(t => t.name === transform.value))
const nCols = computed(() => {
  const n = info.value?.n_columns ?? 1
  return Array.isArray(n) ? n : [n, n]
})
const grouped = computed(() => {
  const g: Record<string, TransformInfo[]> = {}
  for (const t of catalog.value) (g[t.category] ??= []).push(t)
  return g
})
const available = computed(() => [...ws.columns, ...specs.value.map(s => s.name!).filter(Boolean)])
const dtype = (c: string) => ws.version?.schema.find(s => s.name === c)?.dtype ?? ''

function resetForm() {
  cols.value = Array(nCols.value[1]).fill('')
  const p: Record<string, any> = {}
  for (const k of Object.keys(info.value?.params ?? {})) {
    p[k] = k === 'parts' ? ['year', 'month', 'dayofweek'] : k === 'agg' ? 'mean' : k === 'degree' ? 2 : ''
  }
  params.value = p
  featName.value = ''
}
watch([transform, catalog], resetForm)
watch(() => ws.versionId, () => { specs.value = []; preview.value = null; proposals.value = []; loadSets() }, { immediate: true })
// any change to the definitions invalidates the preview (filling in server-resolved names does not)
watch(() => JSON.stringify(specs.value.map(s => [s.transform, s.columns, s.params])), () => { preview.value = null })

async function loadSets() {
  if (!ws.datasetId) return
  try { sets.value = await api.get<FeatureSet[]>('/features/sets', { dataset_id: ws.datasetId }) } catch { sets.value = [] }
}

function cleanParams(p: Record<string, any>): Record<string, any> {
  const out: Record<string, any> = {}
  for (const [k, v] of Object.entries(p)) {
    if (v === '' || v === null || (Array.isArray(v) && !v.length)) continue
    if ((k === 'edges' || k === 'labels') && typeof v === 'string') {
      const parts = v.split(',').map(s => s.trim()).filter(Boolean)
      out[k] = k === 'edges' ? parts.map(Number) : parts
    } else if (['n_bins', 'top_k', 'periods', 'window', 'degree'].includes(k)) out[k] = Number(v)
    else if (k === 'min_share') out[k] = Number(v)
    else out[k] = v
  }
  return out
}

function addSpec() {
  err.value = null
  const chosen = cols.value.filter(Boolean)
  if (chosen.length < nCols.value[0]) { err.value = `「${info.value?.label}」需要選 ${nCols.value[0]} 個欄位`; return }
  specs.value.push({ transform: transform.value, columns: chosen, params: cleanParams(params.value), ...(featName.value.trim() ? { name: featName.value.trim() } : {}) })
  featName.value = ''
}
function addProposal(p: Proposal) {
  if (specs.value.some(s => s.name === p.name)) return
  specs.value.push({ transform: p.transform, columns: p.columns, params: p.params, name: p.name, rationale: p.rationale })
}
const removeSpec = (i: number) => specs.value.splice(i, 1)
const label = (t: string) => catalog.value.find(c => c.name === t)?.label ?? t

async function suggest() {
  busy.value = true; err.value = null
  try {
    const r = await api.post<{ proposals: Proposal[] }>('/features/suggest', { dataset_id: ws.datasetId, version_id: ws.versionId, target: target.value || null, max_n: 10 })
    proposals.value = r.proposals
    if (!r.proposals.length) ok.value = '沒有找到適合自動建議的特徵，可以用左邊手動建立。'
  } catch (e) { err.value = (e as Error).message } finally { busy.value = false }
}

async function runPreview() {
  busy.value = true; err.value = null; ok.value = null
  try {
    // the server re-resolves names, so drop the client-only `rationale` and resolve chained names in order
    preview.value = await api.post('/features/preview', {
      dataset_id: ws.datasetId, version_id: ws.versionId, target: target.value || null,
      specs: specs.value.map(({ rationale: _r, ...s }) => s),
    })
    specs.value.forEach((s, i) => { s.name = preview.value!.specs[i].name })
  } catch (e) { err.value = (e as Error).message; preview.value = null } finally { busy.value = false }
}

async function save(acknowledge = false) {
  if (!preview.value) return
  if (materialize.value && preview.value.stateful && !confirm(
    `寫入資料版本時，${preview.value.stateful_features.join('、')} 會用「全部資料」學習參數，只適合探索。` +
    '訓練模型請直接選用特徵集（系統會在每個訓練折內重新學習）。確定也要寫入新版本？')) return
  busy.value = true; err.value = null; ok.value = null
  try {
    const r = await api.post<FeatureSet & { materialized_version?: { version_number: number } }>('/features/sets', {
      dataset_id: ws.datasetId, version_id: ws.versionId, name: setName.value || 'features', description: setDesc.value || null,
      target: target.value || null, specs: specs.value.map(({ rationale: _r, ...s }) => s),
      materialize: materialize.value, confirm: materialize.value, acknowledge_leakage: acknowledge,
    })
    ok.value = `已登錄「${r.name} v${r.version}」（${r.output_columns.length} 個特徵）。` +
      (r.materialized_version ? `已建立資料版本 v${r.materialized_version.version_number}。` : '到「機器學習」頁選這個特徵集即可訓練。')
    await loadSets()
    if (r.materialized_version) await ws.refreshAfterChange()
  } catch (e) {
    if (e instanceof ApiError && e.code === 'LEAKAGE_DETECTED') {
      if (confirm('偵測到確定的洩漏（見預覽中的紅色項目）。強烈建議先修正。仍要登錄嗎？')) return save(true)
    }
    err.value = (e as Error).message
  } finally { busy.value = false }
}

async function removeSet(f: FeatureSet) {
  if (!confirm(`刪除特徵集「${f.name} v${f.version}」？已訓練的實驗仍保留它的定義。`)) return
  await api.del(`/features/sets/${f.id}`)
  await loadSets()
}
function loadSet(f: FeatureSet) {
  specs.value = f.specs.map(s => ({ ...s }))
  target.value = f.target ?? ''
  setName.value = f.name
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

const sevClass = (s: string) => (s === 'error' ? 'text-danger' : s === 'warning' ? 'text-evidence' : 'text-muted')
const sortedWarnings = computed<Warning[]>(() => {
  const order = { error: 0, warning: 1, info: 2 }
  return [...(preview.value?.warnings ?? [])].sort((a: Warning, b: Warning) => order[a.severity] - order[b.severity])
})
const sampleCols = (rows: Record<string, unknown>[]) => Object.keys(rows[0] ?? {}).map(name => ({ name }))
const fmt = (v: unknown) => (typeof v === 'number' ? Number(v.toPrecision(4)).toString() : v ?? '—')
</script>

<template>
  <NeedDataset>
    <div class="mx-auto grid max-w-7xl gap-5 xl:grid-cols-[22rem_1fr_18rem]">
      <!-- builder -->
      <div class="space-y-5">
        <section class="panel p-5">
          <h2>手動建立特徵</h2>
          <label class="label mt-3" for="tf">轉換方式</label>
          <select id="tf" v-model="transform" class="field w-full">
            <optgroup v-for="(items, cat) in grouped" :key="cat" :label="CATEGORIES[cat] ?? cat">
              <option v-for="t in items" :key="t.name" :value="t.name">{{ t.label }}{{ t.stateful ? ' ·（會學習參數）' : '' }}</option>
            </optgroup>
          </select>
          <p v-if="info" class="mt-1.5 text-xs text-muted">{{ info.description }}</p>

          <form class="mt-4 space-y-3" @submit.prevent="addSpec">
            <div v-for="i in nCols[1]" :key="i">
              <label class="label" :for="`c${i}`">
                {{ transform === 'group_agg' ? (i === 1 ? '分組欄位' : '要計算的數值欄位') : nCols[1] === 2 ? (i === 1 ? '欄位 A' : `欄位 B${nCols[0] === 1 ? '（選填）' : ''}`) : '欄位' }}
              </label>
              <select :id="`c${i}`" v-model="cols[i - 1]" class="field w-full font-mono text-xs">
                <option value="">選擇欄位</option>
                <option v-for="c in available" :key="c" :value="c">{{ c }}<template v-if="dtype(c)">（{{ dtype(c) }}）</template></option>
              </select>
            </div>

            <template v-for="(hint, k) in info?.params ?? {}" :key="k">
              <div v-if="k === 'parts'">
                <span class="label">要拆出的部分</span>
                <div class="flex flex-wrap gap-x-3 gap-y-1">
                  <label v-for="p in PARTS" :key="p" class="flex items-center gap-1 text-sm"><input v-model="params.parts" type="checkbox" :value="p" />{{ PART_LABEL[p] }}</label>
                </div>
              </div>
              <div v-else-if="k === 'order_by' || k === 'group_by'">
                <label class="label" :for="`p-${k}`">{{ k === 'order_by' ? '時間排序欄位（必填）' : '群組欄位（選填）' }}</label>
                <select :id="`p-${k}`" v-model="params[k]" class="field w-full font-mono text-xs">
                  <option value="">{{ k === 'order_by' ? '選擇欄位' : '（不分組）' }}</option>
                  <option v-for="c in ws.columns" :key="c">{{ c }}</option>
                </select>
              </div>
              <div v-else-if="k === 'agg'">
                <label class="label" for="p-agg">統計量</label>
                <select id="p-agg" v-model="params.agg" class="field w-full">
                  <option v-for="a in ['mean', 'median', 'sum', 'count', 'min', 'max', 'std']" :key="a">{{ a }}</option>
                </select>
              </div>
              <div v-else-if="k === 'degree'">
                <label class="label" for="p-deg">次方</label>
                <select id="p-deg" v-model.number="params.degree" class="field w-full"><option :value="2">2（平方）</option><option :value="3">3（立方）</option></select>
              </div>
              <div v-else>
                <label class="label" :for="`p-${k}`">{{ k }}</label>
                <input :id="`p-${k}`" v-model="params[k]" :type="k === 'reference_date' ? 'date' : 'text'" class="field w-full font-mono text-xs" :placeholder="hint" />
              </div>
            </template>

            <div><label class="label" for="fname">特徵名稱（選填，留空自動命名）</label><input id="fname" v-model="featName" class="field w-full font-mono text-xs" /></div>
            <button class="btn w-full justify-center">加入清單</button>
          </form>
        </section>

        <section class="panel p-5">
          <div class="flex flex-wrap items-end gap-3"><h2 class="mr-auto">自動建議</h2>
            <div><label class="label" for="tg-s">目標欄位</label>
              <select id="tg-s" v-model="target" class="field w-44 font-mono text-xs"><option value="">（不指定）</option><option v-for="c in ws.columns" :key="c">{{ c }}</option></select></div>
            <button class="btn" :disabled="busy" @click="suggest">產生建議</button></div>
          <p class="mt-1 text-xs text-muted">依欄位型態與目標欄位推薦。有選目標時，會用 mutual information 排序（僅供參考），而且不會拿目標欄位本身做特徵。</p>
          <Notice v-if="!target" kind="warning" class="mt-2">還沒選目標欄位：建議可能把目標本身拿去做特徵（資料洩漏），也無法排序。建議先選目標。</Notice>
          <ul v-if="proposals.length" class="mt-3 space-y-2">
            <li v-for="p in proposals" :key="p.name" class="rounded border border-line p-2.5 text-sm">
              <div class="flex items-start gap-2">
                <div class="min-w-0 flex-1">
                  <p class="break-all font-mono text-xs">{{ p.name }}</p>
                  <p class="mt-0.5 text-xs text-muted">{{ p.rationale }}</p>
                  <p class="mt-1 flex flex-wrap gap-1.5">
                    <span class="chip">{{ p.label }}</span>
                    <span v-if="p.stateful" class="chip">會學習參數</span>
                    <span class="chip" :class="p.leakage_risk !== 'low' ? 'text-evidence' : ''">洩漏風險 {{ p.leakage_risk === 'low' ? '低' : '中' }}</span>
                    <span v-if="typeof p.score === 'number'" class="chip num">MI {{ p.score.toFixed(3) }}</span>
                  </p>
                </div>
                <button class="btn shrink-0 px-2 py-0.5 text-xs" :disabled="specs.some(s => s.name === p.name)" @click="addProposal(p)">
                  {{ specs.some(s => s.name === p.name) ? '已加入' : '加入' }}</button>
              </div>
            </li>
          </ul>
        </section>
      </div>

      <!-- list + preview -->
      <section class="panel min-w-0 p-5">
        <div class="flex flex-wrap items-end gap-3">
          <h2 class="mr-auto">特徵清單（{{ specs.length }}）</h2>
          <div><label class="label" for="tg">目標欄位（用來檢查洩漏）</label>
            <select id="tg" v-model="target" class="field w-48 font-mono text-xs"><option value="">（不指定）</option><option v-for="c in ws.columns" :key="c">{{ c }}</option></select></div>
          <button class="btn btn-primary" :disabled="busy || !specs.length" @click="runPreview">預覽與檢查</button>
        </div>
        <p v-if="!specs.length" class="mt-4 text-muted">從左邊手動加入，或按「產生建議」挑選候選特徵。預覽不會修改任何資料。</p>
        <ol v-else class="mt-3 space-y-1.5">
          <li v-for="(s, i) in specs" :key="i" class="flex items-center gap-2 rounded border border-line/70 px-3 py-1.5 text-sm">
            <span class="num w-5 text-xs text-muted">{{ i + 1 }}</span>
            <span class="chip">{{ label(s.transform) }}</span>
            <span class="font-mono text-xs">{{ s.columns.join(' , ') }}</span>
            <span v-if="Object.keys(s.params).length" class="truncate font-mono text-[11px] text-muted">{{ JSON.stringify(s.params) }}</span>
            <span class="ml-auto truncate font-mono text-xs text-data">→ {{ s.name ?? '（自動命名）' }}</span>
            <button class="text-xs text-muted hover:text-danger" :aria-label="`移除第 ${i + 1} 個特徵`" @click="removeSpec(i)">✕</button>
          </li>
        </ol>
        <Notice v-if="err" kind="error" class="mt-3">{{ err }}</Notice>
        <Notice v-if="ok" kind="ok" class="mt-3">{{ ok }}</Notice>

        <template v-if="preview">
          <div class="mt-5 flex flex-wrap gap-x-6 gap-y-2">
            <div><p class="text-xs text-muted">新增欄位</p><p class="num text-2xl">{{ preview.new_columns.length }}</p></div>
            <div><p class="text-xs text-muted">會學習參數</p><p class="num text-2xl">{{ preview.stateful_features.length }}</p></div>
            <div><p class="text-xs text-muted">檢查列數</p><p class="num text-2xl">{{ preview.rows.toLocaleString() }}</p></div>
          </div>

          <h3 class="mt-5 text-muted">檢查結果</h3>
          <ul class="mt-1.5 space-y-1 text-sm">
            <li v-for="(w, i) in sortedWarnings" :key="i" :class="sevClass(w.severity)">
              <span class="font-mono text-[11px]">[{{ w.severity === 'error' ? '錯誤' : w.severity === 'warning' ? '注意' : '說明' }}]</span> {{ w.message }}
            </li>
          </ul>
          <Notice v-if="preview.stateful" class="mt-3">
            標準化、分位數分箱、編碼和分組統計會「從資料學習參數」。這裡的預覽是用全部資料計算的；
            用在模型訓練時，系統會在<strong>每個訓練折內</strong>重新學習，避免驗證集與測試集的資訊外洩。
          </Notice>

          <h3 class="mt-5 text-muted">新欄位統計</h3>
          <div class="mt-1.5 overflow-x-auto">
            <table class="w-full text-sm">
              <thead class="text-left text-xs text-muted"><tr><th class="pb-1.5 font-normal">欄位</th><th class="font-normal">型別</th><th class="text-right font-normal">缺失</th><th class="text-right font-normal">不同值</th><th class="text-right font-normal">平均</th><th class="text-right font-normal">最小</th><th class="text-right font-normal">最大</th></tr></thead>
              <tbody>
                <tr v-for="(st, c) in preview.column_stats" :key="c" class="border-t border-line/50">
                  <td class="py-1 font-mono text-xs">{{ c }}</td><td class="font-mono text-xs text-muted">{{ st.dtype }}</td>
                  <td class="num text-right" :class="st.missing_rate > 0.3 ? 'text-evidence' : ''">{{ (st.missing_rate * 100).toFixed(1) }}%</td>
                  <td class="num text-right">{{ st.unique }}</td>
                  <td class="num text-right">{{ fmt(st.mean) }}</td><td class="num text-right">{{ fmt(st.min) }}</td><td class="num text-right">{{ fmt(st.max) }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <div class="mt-5 grid min-w-0 gap-4 2xl:grid-cols-2">
            <div v-if="preview.sample_before.length" class="min-w-0"><h3 class="mb-1.5 text-muted">來源欄位（前 15 列）</h3><DataTable :columns="sampleCols(preview.sample_before)" :rows="preview.sample_before" max-height="300px" /></div>
            <div v-if="preview.sample_after.length" class="min-w-0"><h3 class="mb-1.5 text-muted">新特徵</h3><DataTable :columns="sampleCols(preview.sample_after)" :rows="preview.sample_after" :highlight="preview.new_columns" max-height="300px" /></div>
          </div>

          <form class="mt-6 rounded border border-line p-4" @submit.prevent="save()">
            <h3>登錄到特徵庫</h3>
            <div class="mt-3 grid gap-3 md:grid-cols-2">
              <div><label class="label" for="sn">特徵集名稱（同名會自動加版本號）</label><input id="sn" v-model="setName" class="field w-full" placeholder="例如 churn_features" required /></div>
              <div><label class="label" for="sd">說明（選填）</label><input id="sd" v-model="setDesc" class="field w-full" /></div>
            </div>
            <label class="mt-3 flex items-center gap-2 text-sm"><input v-model="materialize" type="checkbox" /> 同時寫成新的資料版本（方便在 EDA / SQL 查看；訓練模型不需要）</label>
            <button class="btn btn-primary mt-3" :disabled="busy">{{ preview.has_errors ? '有錯誤，仍要登錄…' : '登錄特徵集' }}</button>
          </form>
        </template>
      </section>

      <!-- registry -->
      <section class="panel p-5">
        <h2>特徵庫</h2>
        <p class="mt-1 text-xs text-muted">每個特徵集記錄定義、來源欄位、資料版本與檢查結果。到「機器學習」頁就能選用。</p>
        <p v-if="!sets.length" class="mt-3 text-sm text-muted">這份資料還沒有特徵集。</p>
        <ul class="mt-3 space-y-2">
          <li v-for="f in sets" :key="f.id" class="rounded border border-line p-2.5 text-sm">
            <button class="w-full text-left" @click="expanded = expanded === f.id ? null : f.id">
              <span class="font-medium">{{ f.name }}</span> <span class="num text-xs text-muted">v{{ f.version }}</span>
              <span class="mt-1 flex flex-wrap gap-1.5">
                <span class="chip">{{ f.output_columns.length }} 個特徵</span>
                <span v-if="f.stateful" class="chip">在訓練折內學習</span>
                <span v-if="f.status !== 'validated'" class="chip text-danger">有已確認的風險</span>
                <span v-if="f.created_by.startsWith('agent')" class="chip">AI 建立</span>
                <span v-if="f.materialized_version_id" class="chip">已寫入版本</span>
              </span>
            </button>
            <div class="mt-1.5 flex justify-end"><AddToCase source-type="feature_set" :source-id="f.id" :default-title="`特徵集 ${f.name} v${f.version}`" /></div>
            <div v-if="expanded === f.id" class="mt-2 border-t border-line/50 pt-2 text-xs">
              <p v-if="f.description" class="text-muted">{{ f.description }}</p>
              <p class="text-muted">目標：<span class="font-mono">{{ f.target ?? '—' }}</span> · 來源欄位：<span class="font-mono">{{ f.source_columns.join(', ') }}</span></p>
              <ul class="mt-1.5 space-y-0.5 font-mono">
                <li v-for="c in f.output_columns" :key="c" class="break-all">{{ c }}</li>
              </ul>
              <p class="mt-1.5 font-mono text-[10.5px] text-muted">{{ f.id }} · {{ new Date(f.created_at).toLocaleString() }}</p>
              <div class="mt-2 flex gap-2">
                <button class="btn px-2 py-0.5 text-xs" @click="loadSet(f)">載入編輯</button>
                <RouterLink :to="{ path: '/ml', query: { feature_set: f.id } }" class="btn px-2 py-0.5 text-xs">用來訓練</RouterLink>
                <button class="btn btn-danger ml-auto px-2 py-0.5 text-xs" @click="removeSet(f)">刪除</button>
              </div>
            </div>
          </li>
        </ul>
      </section>
    </div>
  </NeedDataset>
</template>
