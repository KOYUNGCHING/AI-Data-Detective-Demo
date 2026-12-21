import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import { api } from '@/services/api'
import type { CaseDetail, CaseSummary, Evidence } from '@/types/investigation'

const CASE_KEY = 'add.case'
const MODE_KEY = 'add.mode'
export type UiMode = 'professional' | 'guided'

function read(key: string): string | null {
  try { return localStorage.getItem(key) } catch { return null }
}
function write(key: string, v: string | null) {
  try { if (v === null) localStorage.removeItem(key); else localStorage.setItem(key, v) } catch { /* storage unavailable */ }
}

/** Current investigation case + Guided/Professional mode, shared by every page (spec §6.3, §8). */
export const useInvestigation = defineStore('investigation', () => {
  const caseId = ref<string | null>(read(CASE_KEY))
  const cases = ref<CaseSummary[]>([])
  const current = ref<CaseDetail | null>(null)
  const savedMode = read(MODE_KEY)
  const mode = ref<UiMode>(savedMode === 'guided' ? 'guided' : 'professional') // existing users keep Professional
  const modeChosen = ref(savedMode !== null)
  const toast = ref<{ text: string; link?: string } | null>(null)
  let toastTimer: number | undefined

  const guided = computed(() => mode.value === 'guided')
  watch(caseId, v => write(CASE_KEY, v))

  async function init() {
    if (!modeChosen.value) {
      try {
        const prefs = await api.get<Record<string, { mode?: string }>>('/preferences')
        const m = prefs.ui_mode?.mode
        if (m === 'guided' || m === 'professional') { mode.value = m; modeChosen.value = true; write(MODE_KEY, m) }
      } catch { /* offline: keep local default */ }
    }
    await loadCases()
  }

  async function setMode(m: UiMode) {
    mode.value = m; modeChosen.value = true; write(MODE_KEY, m)
    try { await api.put('/preferences/ui_mode', { value: { mode: m } }) } catch { /* local preference still applies */ }
  }

  async function loadCases() {
    try {
      cases.value = await api.get<CaseSummary[]>('/cases')
      if (caseId.value && !cases.value.find(c => c.id === caseId.value)) caseId.value = null
      if (caseId.value) await loadCurrent()
      else current.value = null
    } catch { cases.value = [] }
  }

  async function loadCurrent() {
    if (!caseId.value) { current.value = null; return }
    try { current.value = await api.get<CaseDetail>(`/cases/${caseId.value}`) } catch { current.value = null; caseId.value = null }
  }

  async function selectCase(id: string | null) {
    caseId.value = id
    await loadCurrent()
  }

  function notify(text: string, link?: string) {
    toast.value = { text, link }
    clearTimeout(toastTimer)
    toastTimer = window.setTimeout(() => { toast.value = null }, 5000)
  }

  async function addEvidence(caseIdArg: string, body: Record<string, unknown>) {
    const ev = await api.post<Evidence>(`/cases/${caseIdArg}/evidence`, body)
    if (caseIdArg === caseId.value) await loadCurrent()
    const c = cases.value.find(x => x.id === caseIdArg)
    notify(`已加入「${c?.title ?? '案件'}」的證據板`, '/evidence')
    return ev
  }

  return { caseId, cases, current, mode, modeChosen, guided, toast, init, setMode, loadCases, loadCurrent, selectCase, notify, addEvidence }
})

/** Where a step / evidence link points inside the app. */
export function routeFor(route: string, caseId?: string | null, query: Record<string, string> = {}) {
  if (route === 'case') return { path: caseId ? `/cases/${caseId}` : '/cases', query }
  if (route === 'risks') return { path: '/risks', query }
  if (route === 'reports') return { path: '/reports', query }
  return { path: route, query }
}
