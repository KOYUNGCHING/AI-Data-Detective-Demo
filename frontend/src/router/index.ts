import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'

export interface NavItem { path: string; name: string; label: string; group: string; planned?: string }

export const nav: NavItem[] = [
  { path: '/', name: 'overview', label: '總覽', group: '' },
  { path: '/cases', name: 'cases', label: '案件', group: '' },
  { path: '/tutorial', name: 'tutorial', label: '教學關卡', group: '' },
  { path: '/data', name: 'data', label: '資料集', group: '資料' },
  { path: '/profile', name: 'profile', label: 'Profiling 與品質', group: '資料' },
  { path: '/cleaning', name: 'cleaning', label: 'Cleaning Studio', group: '資料' },
  { path: '/eda', name: 'eda', label: 'Auto EDA', group: '資料' },
  { path: '/statistics', name: 'statistics', label: '統計檢定', group: '資料' },
  { path: '/sql', name: 'sql', label: 'SQL Editor', group: '程式' },
  { path: '/python', name: 'python', label: 'Python Editor', group: '程式' },
  { path: '/features', name: 'features', label: '特徵工程', group: '建模' },
  { path: '/ml', name: 'ml', label: '機器學習', group: '建模' },
  { path: '/evidence', name: 'evidence', label: '證據板', group: '調查' },
  { path: '/risks', name: 'risks', label: '風險中心', group: '調查' },
  { path: '/reports', name: 'reports', label: '報告', group: '調查' },
  { path: '/dashboard', name: 'dashboard', label: 'Dashboard', group: '調查' },
  { path: '/workflows', name: 'workflows', label: '流程', group: '調查' },
  { path: '/settings', name: 'settings', label: '成員與紀錄', group: '設定' },
]

const views: Record<string, () => Promise<unknown>> = {
  overview: () => import('@/views/OverviewView.vue'),
  data: () => import('@/views/DatasetView.vue'),
  profile: () => import('@/views/ProfileView.vue'),
  cleaning: () => import('@/views/CleaningView.vue'),
  eda: () => import('@/views/EDAView.vue'),
  statistics: () => import('@/views/StatisticsView.vue'),
  sql: () => import('@/views/SQLView.vue'),
  python: () => import('@/views/PythonView.vue'),
  features: () => import('@/views/FeaturesView.vue'),
  ml: () => import('@/views/MLView.vue'),
  cases: () => import('@/views/CasesView.vue'),
  tutorial: () => import('@/views/TutorialView.vue'),
  dashboard: () => import('@/views/DashboardView.vue'),
  workflows: () => import('@/views/WorkflowsView.vue'),
  settings: () => import('@/views/SettingsView.vue'),
  evidence: () => import('@/views/EvidenceView.vue'),
  risks: () => import('@/views/RiskCenterView.vue'),
  reports: () => import('@/views/ReportsView.vue'),
}

const routes: RouteRecordRaw[] = nav.map((n): RouteRecordRaw => ({
  path: n.path,
  name: n.name,
  component: (views[n.name] ?? (() => import('@/views/PlannedView.vue'))) as () => Promise<any>,
  meta: { label: n.label, planned: n.planned },
}))
routes.push({ path: '/cases/:id', name: 'case', component: () => import('@/views/CaseView.vue'), meta: { label: '案件' } })
// The agent is a floating sprite now (components/agent/AgentDock.vue); old /agent links open it.
routes.push({ path: '/agent', redirect: { path: '/', query: { agent: 'open' } } })
routes.push({ path: '/:pathMatch(.*)*', redirect: '/' })

export const router = createRouter({ history: createWebHistory(), routes })
