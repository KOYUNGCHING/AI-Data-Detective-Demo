<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import type { ColumnProfile, Profile } from '@/types'
import { CHECK_LABEL } from '@/types'
import NeedDataset from '@/components/common/NeedDataset.vue'
import Notice from '@/components/common/Notice.vue'
import AddToCase from '@/components/case/AddToCase.vue'

const SEMANTIC = ['identifier', 'numeric', 'categorical', 'boolean', 'datetime', 'text', 'constant']
const ws = useWorkspace()
const prof = ref<Profile | null>(null)
const loading = ref(false)
const err = ref<string | null>(null)
const open = ref<string | null>(null)
const filter = ref('')
const severity = ref<'all' | 'error' | 'warning' | 'info'>('all')

async function load() {
  if (!ws.datasetId || !ws.versionId) return
  loading.value = true
  try {
    prof.value = await api.get<Profile>(`/datasets/${ws.datasetId}/profile`, { version_id: ws.versionId })
    err.value = null
  } catch (e) { err.value = (e as Error).message } finally { loading.value = false }
}
watch(() => [ws.datasetId, ws.versionId], load, { immediate: true })

async function override(col: ColumnProfile, value: string) {
  await api.patch(`/datasets/${ws.datasetId}/semantic-types`, { version_id: ws.versionId, overrides: { [col.name]: value === col.inferred_semantic_type ? null : value } })
  await ws.loadVersions()
  await load()
}

const issues = computed(() => (prof.value?.quality_issues ?? []).filter(i => severity.value === 'all' || i.severity === severity.value))
const cols = computed(() => (prof.value?.columns ?? []).filter(c => c.name.toLowerCase().includes(filter.value.toLowerCase())))
const pct = (x: number) => `${(x * 100).toFixed(1)}%`
const n = (x: number | null | undefined) => x === null || x === undefined ? '—' : Math.abs(x) >= 1e5 || (Math.abs(x) < 1e-3 && x !== 0) ? x.toExponential(2) : Number(x.toFixed(3)).toLocaleString()
const sevClass = (s: string) => s === 'error' ? 'text-danger' : s === 'warning' ? 'text-evidence' : 'text-muted'
const sevText: Record<string, string> = { error: '嚴重', warning: '警告', info: '提示' }
</script>

<template>
  <NeedDataset>
    <div class="mx-auto max-w-7xl space-y-5">
      <Notice v-if="err" kind="error">{{ err }}</Notice>
      <p v-if="loading && !prof" class="text-muted">分析欄位中…</p>
      <template v-if="prof">
        <section class="panel p-5">
          <div class="flex flex-wrap items-center gap-3">
            <h2 class="mr-auto">品質檢查 <span class="num text-sm font-normal text-muted">（{{ prof.quality_issues.length }}）</span></h2>
            <AddToCase source-type="profile" :source-id="ws.versionId" default-title="資料概況與品質問題" />
            <div role="radiogroup" aria-label="嚴重度" class="flex gap-1">
              <button v-for="s in ['all', 'error', 'warning', 'info'] as const" :key="s" role="radio" :aria-checked="severity === s"
                      class="chip" :class="severity === s ? '!border-evidence !text-evidence' : ''" @click="severity = s">
                {{ s === 'all' ? '全部' : sevText[s] }}
              </button>
            </div>
          </div>
          <table class="mt-3 w-full text-sm">
            <tbody>
              <tr v-for="(i, k) in issues" :key="k" class="border-t border-line/50">
                <td class="w-16 py-1.5 text-xs" :class="sevClass(i.severity)">{{ sevText[i.severity] }}</td>
                <td class="w-40 font-mono text-[12.5px]">{{ i.column ?? '整份資料' }}</td>
                <td class="w-44 text-muted" :title="i.check">{{ CHECK_LABEL[i.check] ?? i.check }}</td>
                <td :title="i.message">{{ i.message_zh ?? i.message }}
                  <span v-if="i.details?.examples" class="ml-1 font-mono text-xs text-muted">{{ Object.values(i.details.examples as Record<string, string[]>).slice(0, 2).map(v => v.join(' / ')).join('；') }}</span>
                </td>
              </tr>
              <tr v-if="!issues.length"><td class="py-3 text-muted">沒有此類問題。</td></tr>
            </tbody>
          </table>
        </section>

        <section class="panel p-5">
          <div class="flex flex-wrap items-center gap-3">
            <h2 class="mr-auto">欄位</h2>
            <input v-model="filter" class="field w-56" placeholder="搜尋欄位…" aria-label="搜尋欄位" />
          </div>
          <p class="mt-1 text-xs text-muted">語意型別可覆寫：例如整數型的 Customer_ID 應設為 identifier，才不會被拿去算相關係數或當成特徵。</p>
          <div class="mt-3 overflow-x-auto">
            <table class="w-full text-sm">
              <thead class="text-left text-xs text-muted">
                <tr><th class="py-2 font-normal">欄位</th><th class="font-normal">Dtype</th><th class="font-normal">語意型別</th><th class="text-right font-normal">缺失</th><th class="text-right font-normal">唯一值</th><th class="pl-4 font-normal">摘要</th></tr>
              </thead>
              <tbody>
                <template v-for="c in cols" :key="c.name">
                  <tr class="cursor-pointer border-t border-line/50 hover:bg-raised/40" @click="open = open === c.name ? null : c.name">
                    <td class="py-2 font-mono text-[12.5px]"><button class="text-left" :aria-expanded="open === c.name">{{ c.name }}</button></td>
                    <td class="font-mono text-xs text-muted">{{ c.physical_dtype }}</td>
                    <td @click.stop>
                      <select class="field !py-0.5 text-xs" :class="c.semantic_overridden ? '!border-evidence' : ''" :value="c.semantic_type"
                              :aria-label="`${c.name} 的語意型別`" @change="override(c, ($event.target as HTMLSelectElement).value)">
                        <option v-for="s in SEMANTIC" :key="s" :value="s">{{ s }}{{ s === c.inferred_semantic_type ? '（推測）' : '' }}</option>
                      </select>
                    </td>
                    <td class="num text-right" :class="c.null_rate > 0.05 ? 'text-evidence' : ''">{{ pct(c.null_rate) }}</td>
                    <td class="num text-right">{{ c.unique_count.toLocaleString() }}</td>
                    <td class="max-w-md truncate pl-4 text-muted">
                      <template v-if="c.numeric_stats">μ {{ n(c.numeric_stats.mean) }} · 中位數 {{ n(c.numeric_stats.median) }} · [{{ n(c.numeric_stats.min) }}, {{ n(c.numeric_stats.max) }}]</template>
                      <template v-else-if="c.top_values?.length">{{ c.top_values.slice(0, 3).map(t => `${t.value} (${pct(t.proportion)})`).join('、') }}</template>
                    </td>
                  </tr>
                  <tr v-if="open === c.name" class="bg-ink/50">
                    <td colspan="6" class="px-4 py-3">
                      <p class="text-xs text-muted">建議角色：{{ c.role }} · 範例：<span class="font-mono">{{ c.sample_values.join(', ') }}</span></p>
                      <dl v-if="c.numeric_stats" class="mt-2 grid grid-cols-3 gap-x-6 gap-y-1 text-xs sm:grid-cols-6">
                        <template v-for="(v, k) in c.numeric_stats" :key="k"><div><dt class="text-muted">{{ k }}</dt><dd class="num">{{ n(v) }}</dd></div></template>
                      </dl>
                      <ul v-else-if="c.top_values" class="mt-2 grid gap-1 text-xs sm:grid-cols-2">
                        <li v-for="t in c.top_values" :key="t.value" class="flex items-center gap-2">
                          <span class="h-1.5 rounded bg-data" :style="{ width: `${Math.max(t.proportion * 160, 2)}px` }" aria-hidden="true" />
                          <span class="font-mono">{{ t.value }}</span><span class="num text-muted">{{ t.count }}</span>
                        </li>
                      </ul>
                    </td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
        </section>
      </template>
    </div>
  </NeedDataset>
</template>
