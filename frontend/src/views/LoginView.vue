<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '@/services/api'
import { useAuth } from '@/stores/auth'

const auth = useAuth()
const params = new URLSearchParams(location.search)
const invite = params.get('invite')
const mode = ref<'login' | 'setup' | 'invite' | 'signup'>(invite ? 'invite' : auth.status?.needs_setup ? 'setup' : 'login')
const email = ref('')
const name = ref('')
const password = ref('')
const setupToken = ref('')
const err = ref<string | null>(null)
const busy = ref(false)
const inv = ref<{ email: string; role: string; workspace: string; account_exists: boolean } | null>(null)

onMounted(async () => {
  if (invite) {
    try { inv.value = await api.get(`/auth/invitations/${invite}`); email.value = inv.value!.email } catch (e) { err.value = (e as Error).message }
  }
})
const title = computed(() => ({ login: '登入', setup: '建立第一個帳號', invite: '接受邀請', signup: '註冊' })[mode.value])
async function submit() {
  busy.value = true; err.value = null
  try {
    if (mode.value === 'login') await auth.login(email.value, password.value)
    else if (mode.value === 'setup') await auth.register(email.value, name.value, password.value, setupToken.value)
    else if (mode.value === 'signup') await auth.signup(email.value, name.value, password.value)
    else if (invite) await auth.accept(invite, name.value, password.value)
  } catch (e) { err.value = (e as Error).message } finally { busy.value = false }
}
</script>

<template>
  <div class="flex min-h-full items-center justify-center p-6">
    <form class="panel w-full max-w-sm space-y-4 p-6" @submit.prevent="submit">
      <div class="flex items-center gap-2.5">
        <svg width="28" height="28" viewBox="0 0 26 26" aria-hidden="true"><circle cx="11" cy="11" r="7.5" fill="none" stroke="var(--color-evidence)" stroke-width="2.2" /><path d="M16.5 16.5 L23 23" stroke="var(--color-evidence)" stroke-width="2.6" stroke-linecap="round" /></svg>
        <h1 class="!text-lg">AI Data Detective · {{ title }}</h1>
      </div>
      <p v-if="mode === 'setup'" class="text-sm text-muted">這是第一個帳號，會成為所有既有工作區的 owner，之後用邀請連結加入其他成員。</p>
      <p v-if="mode === 'invite' && inv" class="text-sm">你被邀請以 <strong>{{ inv.role }}</strong> 身分加入「{{ inv.workspace }}」。<span v-if="inv.account_exists" class="text-muted">這個 email 已有帳號，請輸入原本的密碼。</span></p>
      <div><label class="label" for="lg-email">Email</label><input id="lg-email" v-model="email" type="email" autocomplete="username" required class="field w-full" :disabled="mode === 'invite'" /></div>
      <div v-if="mode !== 'login' && !(mode === 'invite' && inv?.account_exists)"><label class="label" for="lg-name">名稱</label><input id="lg-name" v-model="name" autocomplete="name" class="field w-full" /></div>
      <div><label class="label" for="lg-pw">密碼<span v-if="mode !== 'login'" class="text-muted">（至少 {{ auth.status?.min_password ?? 10 }} 個字元）</span></label>
        <input id="lg-pw" v-model="password" type="password" :autocomplete="mode === 'login' ? 'current-password' : 'new-password'" required class="field w-full" /></div>
      <div v-if="mode === 'setup' && auth.status?.setup_token_required"><label class="label" for="lg-st">設定碼<span class="text-muted">（部署平台的 ADD_SETUP_TOKEN Secret）</span></label>
        <input id="lg-st" v-model="setupToken" autocomplete="off" required class="field w-full font-mono" /></div>
      <p v-if="err" class="text-sm text-danger" role="alert">{{ err }}</p>
      <button class="btn btn-primary w-full justify-center" :disabled="busy">{{ title }}</button>
      <p v-if="mode === 'login' && auth.status?.allow_signup" class="text-center text-xs text-muted"><button type="button" class="underline" @click="mode = 'signup'">建立新帳號</button></p>
      <p v-if="mode === 'signup'" class="text-center text-xs text-muted"><button type="button" class="underline" @click="mode = 'login'">已經有帳號？登入</button></p>
    </form>
  </div>
</template>
