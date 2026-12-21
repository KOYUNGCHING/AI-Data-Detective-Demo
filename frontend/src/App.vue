<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { nav } from '@/router'
import { api, currentWorkspaceId, WORKSPACE_KEY } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import { useInvestigation } from '@/stores/investigation'
import { PAGE_HELP } from '@/help/content'
import AgentDock from '@/components/agent/AgentDock.vue'
import PageGuide from '@/components/guide/PageGuide.vue'
import TourOverlay from '@/components/tour/TourOverlay.vue'
import { useTour } from '@/stores/tour'
import { useAuth } from '@/stores/auth'
import { useTheme } from '@/stores/theme'
import LoginView from '@/views/LoginView.vue'

const ws = useWorkspace()
const inv = useInvestigation()
const tour = useTour()
const auth = useAuth()
const theme = useTheme()
const route = useRoute()
const demoMode = import.meta.env.VITE_DEMO_MODE === '1'
const workspaces = ref<{ id: string; name: string }[]>([])
const wsId = currentWorkspaceId()
onMounted(async () => {
  await auth.init()
  if (auth.needLogin) return
  ws.loadDatasets()
  inv.init()
  try { workspaces.value = await api.get('/workspaces') } catch { /* backend offline: header shows the error */ }
})

const groups = computed(() => {
  const out: { group: string; items: typeof nav }[] = []
  for (const item of nav) {
    const g = out.find(x => x.group === item.group)
    if (g) g.items.push(item)
    else out.push({ group: item.group, items: [item] })
  }
  return out
})
const label = (name: string, fallback: string) => (inv.guided ? PAGE_HELP[name]?.guidedLabel : null) ?? fallback
const pageName = computed(() => String(route.name ?? ''))

function onDataset(e: Event) { ws.selectDataset((e.target as HTMLSelectElement).value) }
function onVersion(e: Event) { ws.versionId = (e.target as HTMLSelectElement).value }
function onCase(e: Event) { inv.selectCase((e.target as HTMLSelectElement).value || null) }
function switchWorkspace(e: Event) {
  const v = (e.target as HTMLSelectElement).value
  if (v === '__new') {
    const name = prompt('新工作區名稱')
    if (!name) { (e.target as HTMLSelectElement).value = wsId; return }
    api.post<{ id: string }>('/workspaces', { name }).then(w => { localStorage.setItem(WORKSPACE_KEY, w.id); location.assign('/') })
    return
  }
  localStorage.setItem(WORKSPACE_KEY, v)
  localStorage.removeItem('add.selection'); localStorage.removeItem('add.case')
  location.assign('/') // every store reloads inside the new scope
}
</script>

<template>
  <LoginView v-if="auth.ready && auth.needLogin" />
  <div v-else class="flex h-full min-h-0">
    <aside class="hidden w-56 shrink-0 flex-col border-r border-line bg-panel md:flex" aria-label="主要導覽">
      <RouterLink to="/" class="flex items-center gap-2.5 px-4 pb-4 pt-5">
        <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true">
          <circle cx="11" cy="11" r="7.5" fill="none" stroke="var(--color-evidence)" stroke-width="2.2" />
          <path d="M16.5 16.5 L23 23" stroke="var(--color-evidence)" stroke-width="2.6" stroke-linecap="round" />
          <path d="M7.5 13 V10.5 M10 13 V8 M12.5 13 V9.5 M15 13 V11.5" stroke="var(--color-rose)" stroke-width="1.6" stroke-linecap="round" />
        </svg>
        <span class="text-[15px] font-semibold leading-tight">AI Data<br />Detective</span>
      </RouterLink>
      <nav class="flex-1 overflow-y-auto px-2 pb-4" data-tour="nav">
        <div v-for="g in groups" :key="g.group" class="mb-3">
          <p v-if="g.group" class="px-2 pb-1 text-xs text-muted">{{ g.group }}</p>
          <RouterLink
            v-for="item in g.items" :key="item.path" :to="item.path"
            class="flex items-center justify-between rounded px-2 py-1.5 text-[13.5px] text-fg/85 hover:bg-raised"
            active-class="!bg-raised !text-fg" exact-active-class="nav-active"
          >
            <span>{{ label(item.name, item.label) }}</span>
            <span v-if="item.planned" class="text-[11px] text-muted">{{ item.planned }}</span>
          </RouterLink>
        </div>
      </nav>
      <div class="space-y-1 border-t border-line px-3 py-3 text-xs text-muted">
        <label class="block" for="ws-sel">工作區</label>
        <select id="ws-sel" class="field w-full !py-1 text-xs" :value="wsId" @change="switchWorkspace">
          <option v-for="w in workspaces" :key="w.id" :value="w.id">{{ w.name }}</option>
          <option value="__new">＋ 新增工作區…</option>
        </select>
        <p v-if="auth.local && auth.me?.user">{{ auth.me.user.name }} · {{ auth.role }} · <button class="underline" @click="auth.logout()">登出</button></p>
        <p>v0.6{{ demoMode ? ' demo' : '' }} · {{ auth.local ? '帳號模式' : '本機單使用者模式' }}</p>
      </div>
    </aside>

    <div class="flex min-w-0 flex-1 flex-col">
      <header class="flex flex-wrap items-center gap-3 border-b border-line bg-panel/60 px-5 py-2.5">
        <h1 class="mr-auto !text-base">{{ label(pageName, String(route.meta.label ?? '')) }}</h1>
        <RouterLink to="/tutorial" class="btn !py-0.5 text-xs" title="一步一步的互動教學">🎮 教學 <span class="num text-muted">{{ tour.xp }} XP</span></RouterLink>
        <label class="flex items-center gap-2 text-xs text-muted" data-tour="header-case">
          案件
          <select class="field w-44" :value="inv.caseId ?? ''" @change="onCase">
            <option value="">（不使用案件）</option>
            <option v-for="c in inv.cases" :key="c.id" :value="c.id">{{ c.title }}</option>
          </select>
        </label>
        <label class="flex items-center gap-2 text-xs text-muted" data-tour="header-dataset">
          資料集
          <select class="field w-44" :value="ws.datasetId ?? ''" :disabled="!ws.datasets.length" @change="onDataset">
            <option v-if="!ws.datasets.length" value="">尚未上傳</option>
            <option v-for="d in ws.datasets" :key="d.id" :value="d.id">{{ d.name }}</option>
          </select>
        </label>
        <label class="flex items-center gap-2 text-xs text-muted">
          版本
          <select class="field w-48" :value="ws.versionId ?? ''" :disabled="!ws.versions.length" @change="onVersion">
            <option v-for="v in [...ws.versions].reverse()" :key="v.id" :value="v.id">
              v{{ v.version_number }} {{ v.label }}{{ v.id === ws.dataset?.active_version_id ? '（使用中）' : '' }}
            </option>
          </select>
        </label>
        <div class="flex overflow-hidden rounded border border-line text-xs" role="group" aria-label="介面模式" data-tour="mode-toggle">
          <button class="px-2 py-1" :class="!inv.guided ? 'bg-raised text-fg' : 'text-muted'" :aria-pressed="!inv.guided" @click="inv.setMode('professional')">專業</button>
          <button class="px-2 py-1" :class="inv.guided ? 'bg-evidence-soft text-evidence' : 'text-muted'" :aria-pressed="inv.guided" @click="inv.setMode('guided')">引導</button>
        </div>
        <button class="btn !px-2 !py-0.5 text-xs" :aria-label="theme.theme === 'dark' ? '切換到亮色' : '切換到暗色'" :title="theme.theme === 'dark' ? '切換到亮色' : '切換到暗色'" @click="theme.toggle()">
          <svg v-if="theme.theme === 'dark'" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" /></svg>
          <svg v-else width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5z" /></svg>
          {{ theme.theme === 'dark' ? '亮色' : '暗色' }}
        </button>
      </header>
      <div v-if="demoMode" class="border-b border-evidence/30 bg-evidence-soft px-5 py-2 text-xs text-evidence">
        公開展示版：免費主機採單程序模式並限制大型資料；任意 Python 執行已停用。完整架構保留 Redis/RQ workers 與隔離 sandbox。
      </div>
      <div v-if="ws.error" class="border-b border-danger/40 bg-danger/10 px-5 py-2 text-sm text-danger" role="alert">{{ ws.error }}</div>
      <div v-if="!inv.modeChosen" class="flex flex-wrap items-center gap-3 border-b border-evidence/30 bg-evidence-soft px-5 py-2 text-sm">
        <span>第一次使用？<strong>引導模式</strong>會在每頁說明目的、常見錯誤與下一步；<strong>專業模式</strong>只顯示工具。兩者用同一套分析，隨時可以切換。</span>
        <button class="btn !py-0.5 text-xs" @click="inv.setMode('guided'); $router.push('/tutorial')">使用引導模式並開始教學</button>
        <button class="btn !py-0.5 text-xs" @click="inv.setMode('professional')">使用專業模式</button>
      </div>
      <main class="min-h-0 flex-1 overflow-y-auto px-5 py-5">
        <PageGuide :key="pageName" :page="pageName" />
        <RouterView :key="route.fullPath.split('?')[0]" />
      </main>
    </div>
    <div v-if="inv.toast" data-tour="toast" class="panel fixed bottom-5 left-1/2 z-50 -translate-x-1/2 px-4 py-2 text-sm shadow-xl" role="status">
      {{ inv.toast.text }}<RouterLink v-if="inv.toast.link" :to="inv.toast.link" class="ml-3 text-data underline">查看</RouterLink>
    </div>
    <TourOverlay />
    <!-- floating agent: available on every page -->
    <AgentDock />
  </div>
</template>

<style scoped>
.nav-active { box-shadow: inset 2px 0 0 var(--color-evidence); }
</style>
