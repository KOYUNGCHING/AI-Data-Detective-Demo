<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { api, ApiError } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import type { Dataset, DatasetVersion, PreviewPage } from '@/types'
import DataTable from '@/components/common/DataTable.vue'
import Notice from '@/components/common/Notice.vue'

const ws = useWorkspace()

// ---- upload
const maxUploadMb = ref<number | null>(null)
onMounted(async () => {
  try { maxUploadMb.value = (await api.get<{ max_upload_mb: number }>('/config')).max_upload_mb } catch { /* keep generic text */ }
})
const file = ref<File | null>(null)
const inspect = ref<{ format: string; sheets?: string[]; encoding?: string; delimiter?: string; head?: string[] } | null>(null)
const opts = ref({ name: '', encoding: '', delimiter: '', sheet_name: '', missing_tokens: '' })
const uploading = ref(false)
const uploadErr = ref<string | null>(null)
const dragging = ref(false)

async function pick(f: File | null | undefined) {
  if (!f) return
  file.value = f
  opts.value = { name: f.name.replace(/\.[^.]+$/, ''), encoding: '', delimiter: '', sheet_name: '', missing_tokens: '' }
  uploadErr.value = null
  inspect.value = null
  const form = new FormData()
  form.append('file', f)
  try {
    inspect.value = await api.upload('/datasets/inspect', form)
    if (inspect.value?.sheets?.length) opts.value.sheet_name = inspect.value.sheets[0]
  } catch (e) { uploadErr.value = (e as Error).message }
}
function onDrop(e: DragEvent) { dragging.value = false; pick(e.dataTransfer?.files?.[0]) }

async function upload() {
  if (!file.value) return
  uploading.value = true
  uploadErr.value = null
  const form = new FormData()
  form.append('file', file.value)
  for (const [k, v] of Object.entries(opts.value)) if (v) form.append(k, v)
  try {
    const res = await api.upload<{ dataset: Dataset; version: DatasetVersion }>('/datasets', form)
    file.value = null
    inspect.value = null
    await ws.loadDatasets()
    await ws.selectDataset(res.dataset.id)
  } catch (e) {
    uploadErr.value = e instanceof ApiError ? `${e.message}（${e.code}）` : (e as Error).message
  } finally { uploading.value = false }
}

// ---- preview
const page = ref<PreviewPage | null>(null)
const q = ref({ page: 1, page_size: 50, sort_by: null as string | null, sort_desc: false, search: '' })
const previewErr = ref<string | null>(null)
let t: number | undefined

async function loadPreview() {
  if (!ws.datasetId || !ws.versionId) { page.value = null; return }
  try {
    page.value = await api.get<PreviewPage>(`/datasets/${ws.datasetId}/preview`, { version_id: ws.versionId, ...q.value })
    previewErr.value = null
  } catch (e) { previewErr.value = (e as Error).message }
}
watch(() => [ws.datasetId, ws.versionId], () => { q.value.page = 1; loadPreview() }, { immediate: true })
watch(() => q.value.search, () => { clearTimeout(t); t = window.setTimeout(() => { q.value.page = 1; loadPreview() }, 300) })
function sort(col: string) {
  if (q.value.sort_by === col) q.value.sort_desc = !q.value.sort_desc
  else { q.value.sort_by = col; q.value.sort_desc = false }
  loadPreview()
}
function go(p: number) { q.value.page = p; loadPreview() }

async function remove(d: Dataset) {
  if (!confirm(`刪除「${d.name}」及其所有版本？圖表與實驗紀錄會保留。此動作無法復原。`)) return
  await api.del(`/datasets/${d.id}`)
  await ws.loadDatasets()
}
const exportUrl = (fmt: string) => api.url(`/datasets/${ws.datasetId}/export`, { version_id: ws.versionId, format: fmt })
const kb = (n: number) => n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${(n / 1e3).toFixed(0)} KB`
</script>

<template>
  <div class="mx-auto max-w-7xl space-y-5">
    <div class="grid gap-5 lg:grid-cols-[minmax(0,26rem)_1fr]">
      <section class="panel p-5">
        <h2>上傳資料</h2>
        <label
          class="mt-3 flex cursor-pointer flex-col items-center justify-center rounded border border-dashed px-4 py-7 text-center"
          :class="dragging ? 'border-evidence bg-evidence-soft' : 'border-line hover:border-muted'"
          @dragover.prevent="dragging = true" @dragleave="dragging = false" @drop.prevent="onDrop">
          <input type="file" class="sr-only" accept=".csv,.tsv,.txt,.xlsx,.parquet" @change="pick(($event.target as HTMLInputElement).files?.[0])" />
          <span class="font-medium">{{ file ? file.name : '拖放檔案，或點此選擇' }}</span>
          <span class="mt-1 text-xs text-muted">CSV / XLSX / Parquet{{ maxUploadMb === null ? '' : maxUploadMb === 0 ? '，不限大小' : `，上限 ${maxUploadMb >= 1024 ? `${+(maxUploadMb / 1024).toFixed(1)} GB` : `${maxUploadMb} MB`}` }}</span>
        </label>

        <form v-if="file" class="mt-4 grid grid-cols-2 gap-3" @submit.prevent="upload">
          <div class="col-span-2"><label class="label" for="ds-name">資料集名稱</label><input id="ds-name" v-model="opts.name" class="field w-full" /></div>
          <template v-if="inspect?.format === 'csv'">
            <div><label class="label" for="enc">編碼</label><input id="enc" v-model="opts.encoding" class="field w-full" :placeholder="`自動（${inspect.encoding}）`" /></div>
            <div><label class="label" for="delim">分隔符</label>
              <select id="delim" v-model="opts.delimiter" class="field w-full">
                <option value="">自動（{{ inspect.delimiter === '\t' ? 'Tab' : inspect.delimiter }}）</option>
                <option value=",">逗號 ,</option><option value=";">分號 ;</option><option value="\t">Tab</option><option value="|">直線 |</option>
              </select></div>
          </template>
          <div v-if="inspect?.sheets" class="col-span-2"><label class="label" for="sheet">工作表</label>
            <select id="sheet" v-model="opts.sheet_name" class="field w-full"><option v-for="s in inspect.sheets" :key="s">{{ s }}</option></select></div>
          <div class="col-span-2"><label class="label" for="tokens">視為缺失的值（逗號分隔，可留空）</label>
            <input id="tokens" v-model="opts.missing_tokens" class="field w-full" placeholder="例如 N/A,-,unknown" /></div>
          <pre v-if="inspect?.head" class="col-span-2 max-h-28 overflow-auto rounded bg-ink p-2 font-mono text-[11.5px] text-muted">{{ inspect.head.join('\n') }}</pre>
          <div class="col-span-2 flex gap-2">
            <button class="btn btn-primary" :disabled="uploading">{{ uploading ? '上傳中…' : '上傳並建立 v1' }}</button>
            <button type="button" class="btn" @click="file = null">取消</button>
          </div>
        </form>
        <Notice v-if="uploadErr" kind="error" class="mt-3">{{ uploadErr }}</Notice>
      </section>

      <section class="panel p-5">
        <h2>資料集</h2>
        <table v-if="ws.datasets.length" class="mt-3 w-full text-sm">
          <thead class="text-left text-xs text-muted"><tr><th class="pb-2 font-normal">名稱</th><th class="font-normal">SQL 名稱</th><th class="font-normal">格式</th><th class="text-right font-normal">大小</th><th class="text-right font-normal">使用中版本</th><th /></tr></thead>
          <tbody>
            <tr v-for="d in ws.datasets" :key="d.id" class="border-t border-line/60" :class="d.id === ws.datasetId ? 'bg-raised/50' : ''">
              <td class="py-2"><button class="font-medium hover:text-evidence" @click="ws.selectDataset(d.id)">{{ d.name }}</button></td>
              <td class="font-mono text-xs text-muted">{{ d.sql_name }}</td>
              <td class="text-muted">{{ d.format }}</td>
              <td class="num text-right text-muted">{{ kb(d.size_bytes) }}</td>
              <td class="num text-right">v{{ d.active_version?.version_number }} · {{ d.active_version?.row_count.toLocaleString() }} 列</td>
              <td class="pl-3 text-right"><button class="text-xs text-danger hover:underline" @click="remove(d)">刪除</button></td>
            </tr>
          </tbody>
        </table>
        <p v-else class="mt-3 text-muted">尚無資料集。可先試試 <code class="font-mono text-xs">data/samples/</code> 內的範例檔。</p>
      </section>
    </div>

    <section v-if="page" class="panel p-5">
      <div class="flex flex-wrap items-center gap-3">
        <h2 class="mr-auto">預覽 · v{{ ws.version?.version_number }}</h2>
        <input v-model="q.search" class="field w-60" placeholder="搜尋所有欄位…" aria-label="搜尋資料" />
        <a class="btn" :href="exportUrl('csv')">匯出 CSV</a>
        <a class="btn" :href="exportUrl('xlsx')">Excel</a>
        <a class="btn" :href="exportUrl('parquet')">Parquet</a>
      </div>
      <p class="mt-2 text-xs text-muted">共 {{ page.total_rows.toLocaleString() }} 列，點欄位名稱排序。</p>
      <DataTable class="mt-3" :columns="page.columns" :rows="page.rows" sortable :sort-by="q.sort_by" :sort-desc="q.sort_desc" @sort="sort" />
      <div class="mt-3 flex items-center gap-2 text-sm">
        <button class="btn" :disabled="page.page <= 1" @click="go(page.page - 1)">上一頁</button>
        <span class="num text-muted">{{ page.page }} / {{ Math.max(page.total_pages, 1) }}</span>
        <button class="btn" :disabled="page.page >= page.total_pages" @click="go(page.page + 1)">下一頁</button>
        <select v-model.number="q.page_size" class="field ml-auto" aria-label="每頁列數" @change="go(1)">
          <option :value="25">25 列</option><option :value="50">50 列</option><option :value="100">100 列</option><option :value="250">250 列</option>
        </select>
      </div>
    </section>
    <Notice v-if="previewErr" kind="error">{{ previewErr }}</Notice>
  </div>
</template>
