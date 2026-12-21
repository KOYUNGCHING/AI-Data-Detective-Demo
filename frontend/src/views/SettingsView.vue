<script setup lang="ts">
// Phase 6 — workspace members, invitations and the audit log.
import { onMounted, ref } from 'vue'
import { api, currentWorkspaceId } from '@/services/api'
import { useAuth } from '@/stores/auth'
import Notice from '@/components/common/Notice.vue'

interface Member { user_id: string; email: string; name: string; role: string; joined_at: string | null }
const auth = useAuth()
const wsId = currentWorkspaceId()
const members = ref<Member[]>([])
const invites = ref<{ id: string; email: string; role: string; status: string; expires_at: string }[]>([])
const audit = ref<{ id: number; actor: string; action: string; status_code: number; created_at: string; ip: string }[]>([])
const form = ref({ email: '', role: 'analyst' })
const link = ref<string | null>(null)
const err = ref<string | null>(null)
const ROLES = ['owner', 'admin', 'analyst', 'reviewer', 'viewer']
const ROLE_HELP: Record<string, string> = { owner: '全部權限，含成員與 owner 移轉', admin: '管理成員與所有資源', analyst: '建立與修改資料、案件、實驗、Dashboard、報告', reviewer: '檢視、留言', viewer: '唯讀' }

onMounted(load)
async function load() {
  err.value = null
  try {
    members.value = await api.get(`/workspaces/${wsId}/members`)
    if (auth.local && auth.can('admin')) {
      invites.value = await api.get(`/workspaces/${wsId}/invitations`)
      audit.value = await api.get('/audit-events', { limit: 100 })
    } else if (!auth.local) audit.value = await api.get('/audit-events', { limit: 100 })
  } catch (e) { err.value = (e as Error).message }
}
async function invite() {
  err.value = null
  try {
    const r = await api.post<{ token: string }>(`/workspaces/${wsId}/invitations`, form.value)
    link.value = `${location.origin}/?invite=${r.token}`; form.value.email = ''; await load()
  } catch (e) { err.value = (e as Error).message }
}
async function setRole(m: Member, role: string) { try { await api.patch(`/workspaces/${wsId}/members/${m.user_id}`, { role }) } catch (e) { err.value = (e as Error).message } await load() }
async function remove(m: Member) { if (confirm(`把 ${m.name || m.email} 移出工作區？對方會立刻失去存取權。`)) { try { await api.del(`/workspaces/${wsId}/members/${m.user_id}`) } catch (e) { err.value = (e as Error).message } await load() } }
async function revoke(id: string) { await api.del(`/workspaces/${wsId}/invitations/${id}`); await load() }
async function copy() { if (link.value) await navigator.clipboard?.writeText(link.value) }
</script>

<template>
  <div class="mx-auto max-w-5xl space-y-5">
    <Notice v-if="err" kind="error">{{ err }}</Notice>
    <Notice v-if="!auth.local" title="目前是本機單人模式">
      多人協作需要啟用帳號：在 <code>backend/.env</code> 加上 <code>ADD_AUTH_MODE=local</code> 後重啟後端。第一個註冊的人會成為所有既有工作區的 owner，再用這頁的邀請連結加入其他人。
    </Notice>
    <section class="panel p-5">
      <h2>成員</h2>
      <table class="mt-3 w-full text-sm">
        <thead class="text-left text-xs text-muted"><tr><th class="font-normal">名稱</th><th class="font-normal">Email</th><th class="font-normal">角色</th><th /></tr></thead>
        <tbody><tr v-for="m in members" :key="m.user_id" class="border-t border-line/50">
          <td class="py-1.5">{{ m.name }}<span v-if="m.user_id === auth.me?.user?.id" class="ml-1 text-xs text-muted">（你）</span></td><td class="text-muted">{{ m.email }}</td>
          <td><select v-if="auth.local && auth.can('admin')" class="field !py-0.5 text-xs" :value="m.role" :aria-label="`${m.email} 的角色`" @change="setRole(m, ($event.target as HTMLSelectElement).value)">
            <option v-for="r in ROLES" :key="r" :value="r" :title="ROLE_HELP[r]">{{ r }}</option></select><span v-else>{{ m.role }}</span></td>
          <td class="text-right"><button v-if="auth.local && auth.can('admin') && m.user_id !== auth.me?.user?.id" class="text-xs text-muted hover:text-danger" @click="remove(m)">移除</button></td>
        </tr></tbody>
      </table>
      <ul class="mt-3 grid gap-1 text-xs text-muted sm:grid-cols-2"><li v-for="r in ROLES" :key="r"><strong class="text-fg/80">{{ r }}</strong>：{{ ROLE_HELP[r] }}</li></ul>
    </section>

    <section v-if="auth.local && auth.can('admin')" class="panel p-5">
      <h2>邀請成員</h2>
      <form class="mt-3 flex flex-wrap gap-2" @submit.prevent="invite">
        <input v-model="form.email" type="email" required class="field w-64" placeholder="email" aria-label="email" />
        <select v-model="form.role" class="field w-32" aria-label="角色"><option v-for="r in ROLES.filter(r => r !== 'owner')" :key="r" :value="r">{{ r }}</option></select>
        <button class="btn btn-primary">產生邀請連結</button>
      </form>
      <Notice v-if="link" kind="ok" class="mt-3">把這個連結傳給對方（只顯示一次、只能用一次、7 天後失效）：<br /><code class="break-all">{{ link }}</code> <button class="ml-2 underline" type="button" @click="copy">複製</button></Notice>
      <table v-if="invites.length" class="mt-3 w-full text-sm">
        <tbody><tr v-for="i in invites" :key="i.id" class="border-t border-line/50"><td class="py-1">{{ i.email }}</td><td>{{ i.role }}</td><td class="text-muted">{{ i.status }}</td>
          <td class="text-right"><button v-if="i.status === 'pending'" class="text-xs text-muted hover:text-danger" @click="revoke(i.id)">撤回</button></td></tr></tbody>
      </table>
    </section>

    <section v-if="audit.length" class="panel p-5">
      <h2>操作紀錄（最近 100 筆）</h2>
      <p class="mt-1 text-xs text-muted">記錄每一個會改變資料的請求：誰、做了什麼、結果、時間、IP。不記錄請求內容、密碼或權杖。</p>
      <div class="mt-3 max-h-96 overflow-auto"><table class="w-full text-xs">
        <tbody><tr v-for="a in audit" :key="a.id" class="border-t border-line/40"><td class="py-1 pr-2 text-muted">{{ new Date(a.created_at).toLocaleString('zh-TW', { hour12: false }) }}</td><td class="pr-2">{{ a.actor }}</td>
          <td class="pr-2 font-mono">{{ a.action }}</td><td :class="a.status_code >= 400 ? 'text-danger' : 'text-ok'">{{ a.status_code }}</td><td class="text-muted">{{ a.ip }}</td></tr></tbody>
      </table></div>
    </section>
  </div>
</template>
