<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import type { Experiment, Profile } from '@/types'
import NeedDataset from '@/components/common/NeedDataset.vue'
import VersionTrail from '@/components/common/VersionTrail.vue'
import { SEVERITY_ICON, SEVERITY_LABEL, STANCE_LABEL, type CaseSummary, type Report, type RiskFinding, type Stance } from '@/types/investigation'
import { useInvestigation } from '@/stores/investigation'

interface Home {
  cases: CaseSummary[]
  open_risks: (RiskFinding & { case_title: string })[]
  recent_evidence: { id: string; case_id: string; case_title: string; title: string; stance: Stance; created_at: string }[]
  reports: (Report & { case_title: string })[]
}
const inv = useInvestigation()
const home = ref<Home | null>(null)
onMounted(async () => { try { home.value = await api.get<Home>('/home') } catch { /* shown by page error */ } })

const ws = useWorkspace()
const profile = ref<Profile | null>(null)
const experiments = ref<Experiment[]>([])
const runs = ref<{ id: string; type: string; created_at: string }[]>([])
const err = ref<string | null>(null)

async function load() {
  if (!ws.datasetId || !ws.versionId) return
  err.value = null
  try {
    const [p, e, r] = await Promise.all([
      api.get<Profile>(`/datasets/${ws.datasetId}/profile`, { version_id: ws.versionId }),
      api.get<Experiment[]>('/experiments', { dataset_id: ws.datasetId }),
      api.get<typeof runs.value>('/analysis-runs', { dataset_id: ws.datasetId, limit: 8 }),
    ])
    profile.value = p; experiments.value = e; runs.value = r
  } catch (e) { err.value = (e as Error).message }
}
watch(() => [ws.datasetId, ws.versionId], load, { immediate: true })

const stats = computed(() => profile.value ? [
  { label: '資料列', value: profile.value.row_count.toLocaleString() },
  { label: '欄位', value: profile.value.column_count },
  { label: '缺失儲存格', value: `${(profile.value.missing_rate * 100).toFixed(1)}%` },
  { label: '重複列', value: profile.value.duplicate_rows.toLocaleString() },
  { label: '實驗', value: experiments.value.length },
] : [])
const findings = computed(() => (profile.value?.quality_issues ?? []).filter(i => i.severity !== 'info').slice(0, 6))
const fmtTime = (s: string) => new Date(s).toLocaleString('zh-TW', { hour12: false })
</script>

<template>
  <div class="mx-auto mb-5 max-w-6xl">
    <section v-if="home" class="grid gap-5 lg:grid-cols-3">
      <div class="panel p-5">
        <div class="flex items-baseline"><h2 class="mr-auto">案件</h2><RouterLink to="/cases" class="text-sm text-data hover:underline">全部／新增</RouterLink></div>
        <ul v-if="home.cases.length" class="mt-3 space-y-2 text-sm">
          <li v-for="c in home.cases.slice(0, 5)" :key="c.id" class="flex gap-2">
            <RouterLink :to="`/cases/${c.id}`" class="min-w-0 flex-1 truncate hover:underline" @click="inv.selectCase(c.id)">{{ c.title }}</RouterLink>
            <span class="num text-xs text-muted">{{ c.progress?.steps_done }}/{{ c.progress?.steps_total }}</span>
          </li>
        </ul>
        <p v-else class="mt-3 text-sm text-muted">還沒有案件。<RouterLink to="/cases" class="text-data underline">從範例開始</RouterLink>，或直接使用下方的專業工作區。</p>
      </div>
      <div class="panel p-5">
        <h2>未解決的風險</h2>
        <ul v-if="home.open_risks.length" class="mt-3 space-y-1.5 text-sm">
          <li v-for="r in home.open_risks.slice(0, 5)" :key="r.id" class="flex gap-2">
            <span :title="SEVERITY_LABEL[r.severity]">{{ SEVERITY_ICON[r.severity] }}</span>
            <RouterLink to="/risks" class="min-w-0 flex-1 truncate hover:underline" @click="inv.selectCase(r.case_id)">{{ r.title }}</RouterLink>
          </li>
        </ul>
        <p v-else class="mt-3 text-sm text-muted">沒有未處理的風險（或尚未掃描）。</p>
      </div>
      <div class="panel p-5">
        <h2>最近的證據與報告</h2>
        <ul class="mt-3 space-y-1.5 text-sm">
          <li v-for="e in home.recent_evidence.slice(0, 4)" :key="e.id" class="truncate"><span class="chip mr-1">{{ STANCE_LABEL[e.stance] }}</span>{{ e.title }}</li>
          <li v-for="r in home.reports.slice(0, 2)" :key="r.id" class="truncate">📄 <RouterLink :to="{ path: '/reports', query: { report: r.id } }" class="hover:underline" @click="inv.selectCase(r.case_id)">{{ r.title }}</RouterLink></li>
        </ul>
        <p v-if="!home.recent_evidence.length && !home.reports.length" class="mt-3 text-sm text-muted">在任何結果旁按「＋ 證據」開始收集。</p>
      </div>
    </section>
  </div>
  <NeedDataset>
    <div class="mx-auto max-w-6xl space-y-5">
      <p v-if="err" class="text-danger">{{ err }}</p>
      <section class="panel flex flex-wrap divide-x divide-line">
        <div v-for="s in stats" :key="s.label" class="min-w-[9rem] flex-1 px-5 py-4">
          <p class="text-xs text-muted">{{ s.label }}</p>
          <p class="num mt-1 text-2xl">{{ s.value }}</p>
        </div>
      </section>

      <div class="grid gap-5 lg:grid-cols-[1.3fr_1fr]">
        <section class="panel p-5">
          <div class="flex items-baseline justify-between">
            <h2>待查線索</h2>
            <RouterLink to="/profile" class="text-sm text-data hover:underline">查看完整 Profiling</RouterLink>
          </div>
          <ul v-if="findings.length" class="mt-3 space-y-2">
            <li v-for="(f, i) in findings" :key="i" class="flex gap-3 border-l-2 py-1 pl-3"
                :class="f.severity === 'error' ? 'border-danger' : 'border-evidence'">
              <span class="w-32 shrink-0 truncate font-mono text-[12.5px]">{{ f.column ?? '整份資料' }}</span>
              <span class="text-fg/85" :title="f.message">{{ f.message_zh ?? f.message }}</span>
            </li>
          </ul>
          <p v-else class="mt-3 text-muted">目前版本沒有警告等級以上的品質問題。</p>
          <div class="mt-5 flex flex-wrap gap-2">
            <RouterLink to="/cleaning" class="btn">開始清理</RouterLink>
            <RouterLink to="/eda" class="btn">執行 Auto EDA</RouterLink>
            <RouterLink to="/sql" class="btn">開啟 SQL Editor</RouterLink>
          </div>
        </section>

        <section class="panel p-5">
          <h2>版本軌跡</h2>
          <p class="mt-1 text-xs text-muted">原始資料永不覆寫；每一步清理都是一個新版本。</p>
          <VersionTrail class="mt-3" />
        </section>
      </div>

      <div class="grid gap-5 lg:grid-cols-2">
        <section class="panel p-5">
          <h2>最近的實驗</h2>
          <table v-if="experiments.length" class="mt-3 w-full text-sm">
            <tbody>
              <tr v-for="e in experiments.slice(0, 6)" :key="e.id" class="border-b border-line/50 last:border-0">
                <td class="py-1.5">{{ e.name }}</td>
                <td class="text-muted">{{ e.task_type }}</td>
                <td class="num text-right">{{ e.metrics?.validation?.[e.config.primary_metric]?.toFixed?.(3) ?? e.metrics?.unsupervised?.[e.config.primary_metric]?.toFixed?.(3) ?? '—' }}</td>
                <td class="pl-3 text-right text-xs" :class="e.status === 'failed' ? 'text-danger' : 'text-muted'">{{ e.status }}</td>
              </tr>
            </tbody>
          </table>
          <p v-else class="mt-3 text-muted">還沒有實驗。到「機器學習」設定第一個模型。</p>
        </section>
        <section class="panel p-5">
          <h2>最近的分析</h2>
          <ul v-if="runs.length" class="mt-3 space-y-1.5 text-sm">
            <li v-for="r in runs" :key="r.id" class="flex justify-between gap-3">
              <span>{{ r.type === 'eda' ? 'Auto EDA' : r.type.replace('stat:', '統計：') }}</span>
              <span class="text-xs text-muted">{{ fmtTime(r.created_at) }}</span>
            </li>
          </ul>
          <p v-else class="mt-3 text-muted">還沒有分析紀錄。</p>
        </section>
      </div>
    </div>
  </NeedDataset>
</template>
