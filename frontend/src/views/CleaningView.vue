<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api, ApiError } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import DataTable from '@/components/common/DataTable.vue'
import NeedDataset from '@/components/common/NeedDataset.vue'
import Notice from '@/components/common/Notice.vue'
import VersionTrail from '@/components/common/VersionTrail.vue'

const ws = useWorkspace()

const OPS = [
  { id: 'replace_missing_tokens', label: '自訂缺失標記', hint: '把 N/A、- 之類的字串視為缺失。0 不會被當成缺失。' },
  { id: 'fill_missing', label: '填補缺失值', hint: '數值：mean / median；類別：mode / 新類別；時間序列：ffill / bfill / 內插（可分組與排序）。' },
  { id: 'drop_missing', label: '刪除缺失列', hint: '屬於高影響變更，需要確認。' },
  { id: 'drop_duplicates', label: '移除重複列', hint: '完全重複，或依指定的 key 欄位判斷。' },
  { id: 'flag_outliers', label: '標記離群值', hint: '預設只新增 <欄位>__outlier 旗標，不刪資料。' },
  { id: 'convert_type', label: '轉換型別', hint: '無法解析的值會變成缺失，預覽會顯示數量。' },
  { id: 'extract_number', label: '擷取數字＋換算單位', hint: '把「25坪」「82.6 m2」變成數字；每種單位填一個倍數，換算成同一單位。沒有單位的值維持原數字。' },
  { id: 'standardize_categories', label: '統一類別寫法', hint: '自動合併只差大小寫或空白的類別，可手動調整對應表。' },
  { id: 'flag_invalid', label: '規則檢查', hint: '數值或日期範圍、必填。新增 <欄位>__invalid 旗標。' },
  { id: 'drop_columns', label: '刪除欄位', hint: '屬於高影響變更，需要確認。' },
  { id: 'rename_column', label: '重新命名欄位', hint: '' },
] as const
type OpId = typeof OPS[number]['id']

const method = ref<OpId>('fill_missing')
const p = ref<Record<string, any>>({})
const mappingText = ref('')
const unitsText = ref('m2=>0.3025\n坪=>1')
const preview = ref<Record<string, any> | null>(null)
const err = ref<string | null>(null)
const done = ref<string | null>(null)
const busy = ref(false)

function reset() {
  const defaults: Record<OpId, Record<string, any>> = {
    replace_missing_tokens: { tokens: 'N/A, -, NA, null', columns: [] },
    fill_missing: { columns: [], strategy: 'median', value: '', group_by: '', order_by: '' },
    drop_missing: { columns: [], how: 'any' },
    drop_duplicates: { subset: [], keep: 'first' },
    flag_outliers: { column: '', method: 'iqr', threshold: '', action: 'flag' },
    convert_type: { column: '', target: 'numeric', format: '' },
    extract_number: { column: '' },
    standardize_categories: { column: '' },
    flag_invalid: { column: '', min: '', max: '', required: false },
    drop_columns: { columns: [] },
    rename_column: { column: '', new_name: '' },
  }
  p.value = { ...defaults[method.value] }
  mappingText.value = ''
  preview.value = null
  err.value = null
}
watch(method, reset, { immediate: true })
watch(() => ws.versionId, () => { preview.value = null })

function payload(): Record<string, any> {
  const out: Record<string, any> = {}
  for (const [k, v] of Object.entries(p.value)) {
    if (v === '' || v === null || (Array.isArray(v) && !v.length)) continue
    out[k] = v
  }
  if (method.value === 'replace_missing_tokens') out.tokens = String(p.value.tokens).split(',').map(s => s.trim()).filter(Boolean)
  if (method.value === 'extract_number') {
    out.units = Object.fromEntries(unitsText.value.split('\n').map(l => l.split('=>').map(x => x.trim())).filter(x => x.length === 2 && x[0] && x[1] !== '').map(([u, f]) => [u, Number(f)]))
  }
  if (method.value === 'standardize_categories' && mappingText.value.trim()) {
    out.mapping = Object.fromEntries(mappingText.value.split('\n').map(l => l.split('=>').map(s => s.trimEnd())).filter(x => x.length === 2))
  }
  return out
}

async function suggest() {
  if (!p.value.column) return
  const r = await api.get<{ mapping: Record<string, string> }>('/cleaning/suggest-mapping', { dataset_id: ws.datasetId, version_id: ws.versionId, column: p.value.column })
  mappingText.value = Object.entries(r.mapping).map(([a, b]) => `${a}=>${b}`).join('\n')
}

async function runPreview() {
  busy.value = true; err.value = null; done.value = null
  try {
    preview.value = await api.post('/cleaning/preview', { dataset_id: ws.datasetId, version_id: ws.versionId, method: method.value, params: payload() })
  } catch (e) { err.value = (e as Error).message; preview.value = null } finally { busy.value = false }
}

async function apply() {
  if (!preview.value) return
  if (preview.value.high_impact && !confirm(`這是高影響變更：影響 ${preview.value.affected_rows} 列（${(preview.value.affected_rate * 100).toFixed(1)}%）。會建立新版本，原版本仍保留。確定套用？`)) return
  busy.value = true; err.value = null
  try {
    const r = await api.post<{ version: { version_number: number } }>('/cleaning/apply', {
      dataset_id: ws.datasetId, version_id: ws.versionId, method: method.value, params: payload(), confirm: preview.value.high_impact,
    })
    done.value = `已建立 v${r.version.version_number} 並設為使用中版本。`
    preview.value = null
    await ws.refreshAfterChange()
  } catch (e) { err.value = e instanceof ApiError ? e.message : (e as Error).message } finally { busy.value = false }
}

const op = computed(() => OPS.find(o => o.id === method.value)!)
const touched = computed(() => {
  const x = p.value.columns ?? p.value.subset ?? (p.value.column ? [p.value.column] : [])
  return [...x, ...((preview.value?.details?.added_columns as string[]) ?? [])]
})
const sampleCols = (rows: Record<string, unknown>[]) => Object.keys(rows[0] ?? {}).map(name => ({ name }))
</script>

<template>
  <NeedDataset>
    <div class="mx-auto grid max-w-7xl gap-5 xl:grid-cols-[22rem_1fr_16rem]">
      <section class="panel p-5">
        <h2>清理步驟</h2>
        <label class="label mt-3" for="op">操作</label>
        <select id="op" v-model="method" class="field w-full">
          <option v-for="o in OPS" :key="o.id" :value="o.id">{{ o.label }}</option>
        </select>
        <p v-if="op.hint" class="mt-1.5 text-xs text-muted">{{ op.hint }}</p>

        <form class="mt-4 space-y-3" @submit.prevent="runPreview">
          <!-- multi-column pickers -->
          <div v-if="'columns' in p || 'subset' in p">
            <label class="label">{{ 'subset' in p ? 'Key 欄位（留空 = 全部欄位）' : method === 'replace_missing_tokens' || method === 'drop_missing' ? '欄位（留空 = 全部）' : '欄位' }}</label>
            <select v-model="p[('subset' in p) ? 'subset' : 'columns']" multiple class="field h-32 w-full font-mono text-xs">
              <option v-for="c in ws.columns" :key="c" :value="c">{{ c }}</option>
            </select>
          </div>
          <div v-if="'column' in p">
            <label class="label" for="col">欄位</label>
            <select id="col" v-model="p.column" class="field w-full font-mono text-xs">
              <option value="" disabled>選擇欄位</option>
              <option v-for="c in ws.columns" :key="c" :value="c">{{ c }}</option>
            </select>
          </div>

          <div v-if="method === 'replace_missing_tokens'"><label class="label" for="tok">標記（逗號分隔）</label><input id="tok" v-model="p.tokens" class="field w-full" /></div>

          <template v-if="method === 'fill_missing'">
            <div><label class="label" for="st">策略</label>
              <select id="st" v-model="p.strategy" class="field w-full">
                <option value="median">median（數值）</option><option value="mean">mean（數值）</option><option value="mode">mode</option>
                <option value="constant">常數</option><option value="new_category">新類別（如 Missing）</option>
                <option value="ffill">forward fill</option><option value="bfill">backward fill</option><option value="interpolate">內插（數值）</option>
              </select></div>
            <div v-if="['constant', 'new_category'].includes(p.strategy)"><label class="label" for="val">值</label><input id="val" v-model="p.value" class="field w-full" /></div>
            <div v-if="['ffill', 'bfill', 'interpolate'].includes(p.strategy)" class="grid grid-cols-2 gap-2">
              <div><label class="label" for="ob">排序欄位</label><select id="ob" v-model="p.order_by" class="field w-full"><option value="">（原順序）</option><option v-for="c in ws.columns" :key="c">{{ c }}</option></select></div>
              <div><label class="label" for="gb">分組欄位</label><select id="gb" v-model="p.group_by" class="field w-full"><option value="">（不分組）</option><option v-for="c in ws.columns" :key="c">{{ c }}</option></select></div>
            </div>
          </template>

          <div v-if="method === 'drop_missing'"><label class="label" for="how">條件</label>
            <select id="how" v-model="p.how" class="field w-full"><option value="any">任一欄缺失就刪</option><option value="all">所選欄全部缺失才刪</option></select></div>
          <div v-if="method === 'drop_duplicates'"><label class="label" for="keep">保留</label>
            <select id="keep" v-model="p.keep" class="field w-full"><option value="first">第一筆</option><option value="last">最後一筆</option></select></div>

          <template v-if="method === 'flag_outliers'">
            <div class="grid grid-cols-2 gap-2">
              <div><label class="label" for="om">方法</label><select id="om" v-model="p.method" class="field w-full"><option value="iqr">IQR</option><option value="zscore">Z-score</option><option value="modified_zscore">Modified Z</option></select></div>
              <div><label class="label" for="th">門檻</label><input id="th" v-model="p.threshold" class="field w-full" :placeholder="p.method === 'iqr' ? '1.5' : p.method === 'zscore' ? '3' : '3.5'" /></div>
            </div>
            <div><label class="label" for="act">處理方式</label><select id="act" v-model="p.action" class="field w-full"><option value="flag">只標記（建議）</option><option value="remove">刪除離群列</option></select></div>
          </template>

          <template v-if="method === 'convert_type'">
            <div><label class="label" for="tg">目標型別</label><select id="tg" v-model="p.target" class="field w-full"><option>numeric</option><option>datetime</option><option>boolean</option><option>categorical</option><option>string</option></select></div>
            <div v-if="p.target === 'datetime'"><label class="label" for="fmt">日期格式（可留空自動判斷）</label><input id="fmt" v-model="p.format" class="field w-full font-mono" placeholder="%Y-%m-%d" /></div>
          </template>

          <div v-if="method === 'extract_number'">
            <label class="label" for="units">單位換算（每行 單位=>倍數）</label>
            <textarea id="units" v-model="unitsText" rows="4" class="field w-full font-mono text-xs" />
            <p class="mt-1 text-xs text-muted">例：換成坪時 m2=>0.3025（1 m² = 0.3025 坪）、坪=>1。預覽會列出找到的單位；沒填倍數的單位會變成缺失。</p>
          </div>

          <div v-if="method === 'standardize_categories'">
            <div class="flex items-center justify-between"><label class="label" for="map">對應表（每行 舊值=>新值）</label>
              <button type="button" class="text-xs text-data hover:underline" :disabled="!p.column" @click="suggest">自動建議</button></div>
            <textarea id="map" v-model="mappingText" rows="5" class="field w-full font-mono text-xs" placeholder="留空則自動合併大小寫 / 空白差異" />
          </div>

          <template v-if="method === 'flag_invalid'">
            <div class="grid grid-cols-2 gap-2">
              <div><label class="label" for="mn">最小值</label><input id="mn" v-model="p.min" class="field w-full" /></div>
              <div><label class="label" for="mx">最大值</label><input id="mx" v-model="p.max" class="field w-full" /></div>
            </div>
            <label class="flex items-center gap-2 text-sm"><input v-model="p.required" type="checkbox" /> 必填（缺失視為無效）</label>
          </template>

          <div v-if="method === 'rename_column'"><label class="label" for="nn">新名稱</label><input id="nn" v-model="p.new_name" class="field w-full" /></div>

          <button class="btn btn-primary w-full justify-center" :disabled="busy">預覽變更</button>
        </form>
        <Notice v-if="err" kind="error" class="mt-3">{{ err }}</Notice>
        <Notice v-if="done" kind="ok" class="mt-3">{{ done }}</Notice>
      </section>

      <section class="panel min-w-0 p-5">
        <h2>預覽</h2>
        <p v-if="!preview" class="mt-3 text-muted">設定左側參數後按「預覽變更」。預覽不會修改任何資料。</p>
        <template v-else>
          <div class="mt-3 flex flex-wrap items-center gap-x-6 gap-y-2">
            <div><p class="text-xs text-muted">受影響列</p><p class="num text-2xl" :class="preview.high_impact ? 'text-evidence' : ''">{{ preview.affected_rows.toLocaleString() }}</p></div>
            <div v-for="(label, k) in { rows: '列數', columns: '欄數', missing_cells: '缺失儲存格' }" :key="k">
              <p class="text-xs text-muted">{{ label }}</p>
              <p class="num text-lg">{{ preview.before_after[k][0].toLocaleString() }} <span class="text-muted">→</span> {{ preview.before_after[k][1].toLocaleString() }}</p>
            </div>
            <button class="btn btn-primary ml-auto" :disabled="busy" @click="apply">{{ preview.high_impact ? '確認並建立新版本' : '套用並建立新版本' }}</button>
          </div>
          <Notice v-if="preview.high_impact" kind="warning" class="mt-3">高影響變更：會移除列或欄，或影響超過 10% 的資料，套用前需要確認。</Notice>
          <Notice v-if="preview.details?.coerced_to_missing && preview.details.coerced_to_missing / preview.before_after.rows[0] > 0.2" kind="warning" class="mt-3">
            {{ preview.details.coerced_to_missing.toLocaleString() }} 個值（{{ (preview.details.coerced_to_missing / preview.before_after.rows[0] * 100).toFixed(0) }}%）無法轉換，會變成缺失。比例這麼高，通常是選錯欄位或目標型別，請再確認一次。
          </Notice>
          <p v-else-if="preview.details?.coerced_to_missing" class="mt-2 text-sm text-evidence">{{ preview.details.coerced_to_missing }} 個值無法轉換，會變成缺失。</p>
          <p v-if="preview.details?.units_found" class="mt-2 text-sm text-muted">找到的單位：<span class="font-mono">{{ Object.entries(preview.details.units_found).map(([u, n]) => `${u} ×${n}`).join('、') }}</span></p>
          <Notice v-if="preview.details?.unknown_units && Object.keys(preview.details.unknown_units).length" kind="warning" class="mt-2">沒有設定倍數的單位：<span class="font-mono">{{ Object.keys(preview.details.unknown_units).join('、') }}</span>（這些值會變成缺失，請在左邊補上倍數）</Notice>
          <p v-if="preview.details?.fill_values && Object.keys(preview.details.fill_values).length" class="mt-2 text-sm text-muted">填補值：<span class="font-mono">{{ preview.details.fill_values }}</span></p>
          <div class="mt-4 grid min-w-0 gap-4 2xl:grid-cols-2">
            <div v-if="preview.sample_before.length" class="min-w-0"><h3 class="mb-1.5 text-muted">變更前（範例）</h3><DataTable :columns="sampleCols(preview.sample_before)" :rows="preview.sample_before" :highlight="touched" max-height="320px" /></div>
            <div v-if="preview.sample_after.length" class="min-w-0"><h3 class="mb-1.5 text-muted">變更後</h3><DataTable :columns="sampleCols(preview.sample_after)" :rows="preview.sample_after" :highlight="touched" max-height="320px" /></div>
          </div>
        </template>
      </section>

      <section class="panel p-5">
        <h2>版本軌跡</h2>
        <VersionTrail class="mt-3" />
      </section>
    </div>
  </NeedDataset>
</template>
