import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '@/services/api'

export interface Me {
  user: { id: string; email: string; name: string } | null
  auth_mode: 'none' | 'local'
  workspace_id: string
  role: 'owner' | 'admin' | 'analyst' | 'reviewer' | 'viewer'
  memberships?: { workspace_id: string; name: string; role: string }[]
}
export interface AuthStatus { auth_mode: 'none' | 'local'; needs_setup: boolean; allow_signup: boolean; setup_token_required?: boolean; min_password: number }

const RANK: Record<string, number> = { viewer: 1, reviewer: 2, analyst: 3, admin: 4, owner: 5 }

/** Phase 6 — who is signed in and what they may do. In `none` mode everything works as before. */
export const useAuth = defineStore('auth', () => {
  const status = ref<AuthStatus | null>(null)
  const me = ref<Me | null>(null)
  const needLogin = ref(false)
  const ready = ref(false)

  const local = computed(() => status.value?.auth_mode === 'local')
  const role = computed(() => me.value?.role ?? 'owner')
  const can = (min: keyof typeof RANK) => (RANK[role.value] ?? 0) >= RANK[min]

  async function init() {
    window.addEventListener('add:auth-required', () => { if (local.value) { needLogin.value = true; me.value = null } })
    try {
      status.value = await api.get<AuthStatus>('/auth/status')
      if (status.value.auth_mode === 'local') {
        try { me.value = await api.get<Me>('/me'); needLogin.value = false } catch { needLogin.value = true }
      } else me.value = await api.get<Me>('/me')
    } catch { /* backend offline: the page shows its own error */ }
    ready.value = true
  }
  async function after() { me.value = await api.get<Me>('/me'); needLogin.value = false; location.reload() }
  async function login(email: string, password: string) { await api.post('/auth/login', { email, password }); await after() }
  async function register(email: string, name: string, password: string, setupToken?: string) {
    await api.post('/auth/register', { email, name, password, setup_token: setupToken || null }); await after()
  }
  async function signup(email: string, name: string, password: string) { await api.post('/auth/signup', { email, name, password }); await after() }
  async function accept(token: string, name: string, password: string) {
    await api.post('/auth/accept-invite', { token, name, password })
    history.replaceState(null, '', location.pathname)
    await after()
  }
  async function logout() { await api.post('/auth/logout'); me.value = null; needLogin.value = true }

  return { status, me, needLogin, ready, local, role, can, init, login, register, signup, accept, logout }
})
