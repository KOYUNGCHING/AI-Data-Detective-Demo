<script setup lang="ts">
// Phase 6 — threaded comments on a case / evidence / dashboard / report (reviewer+ can write).
import { computed, ref, watch } from 'vue'
import { api } from '@/services/api'
import { useAuth } from '@/stores/auth'

interface C { id: string; parent_id: string | null; body: string; author: string; resolved: boolean; created_at: string; can_edit: boolean }
const props = defineProps<{ resourceType: string; resourceId: string; compact?: boolean }>()
const auth = useAuth()
const items = ref<C[]>([])
const text = ref('')
const replyTo = ref<string | null>(null)
const err = ref<string | null>(null)
const open = ref(!props.compact)

async function load() { try { items.value = await api.get<C[]>('/comments', { resource_type: props.resourceType, resource_id: props.resourceId }) } catch (e) { err.value = (e as Error).message } }
watch(() => props.resourceId, load, { immediate: true })
const roots = computed(() => items.value.filter(c => !c.parent_id))
const replies = (id: string) => items.value.filter(c => c.parent_id === id)
async function send() {
  if (!text.value.trim()) return
  err.value = null
  try { await api.post('/comments', { resource_type: props.resourceType, resource_id: props.resourceId, body: text.value, parent_id: replyTo.value }); text.value = ''; replyTo.value = null; await load() }
  catch (e) { err.value = (e as Error).message }
}
async function resolve(c: C) { await api.patch(`/comments/${c.id}`, { resolved: !c.resolved }); await load() }
async function remove(c: C) { if (confirm('刪除這則留言？')) { await api.del(`/comments/${c.id}`); await load() } }
const when = (s: string) => new Date(s).toLocaleString('zh-TW', { hour12: false })
</script>

<template>
  <div class="text-sm">
    <button v-if="compact" class="text-xs text-muted hover:text-fg" :aria-expanded="open" @click="open = !open">💬 留言 {{ items.length || '' }}</button>
    <div v-if="open" class="mt-2 space-y-2">
      <div v-for="c in roots" :key="c.id" class="rounded border border-line/60 p-2" :class="c.resolved ? 'opacity-60' : ''">
        <p class="text-xs text-muted">{{ c.author }} · {{ when(c.created_at) }}<span v-if="c.resolved" class="ml-1 text-ok">已解決</span></p>
        <p class="whitespace-pre-wrap">{{ c.body }}</p>
        <div v-for="r in replies(c.id)" :key="r.id" class="ml-4 mt-1.5 border-l border-line pl-2">
          <p class="text-xs text-muted">{{ r.author }} · {{ when(r.created_at) }}</p><p class="whitespace-pre-wrap">{{ r.body }}</p>
        </div>
        <div v-if="auth.can('reviewer')" class="mt-1 flex gap-3 text-xs text-muted">
          <button class="hover:text-fg" @click="replyTo = c.id">回覆</button>
          <button class="hover:text-fg" @click="resolve(c)">{{ c.resolved ? '重新開啟' : '標記解決' }}</button>
          <button v-if="c.can_edit" class="hover:text-danger" @click="remove(c)">刪除</button>
        </div>
      </div>
      <p v-if="!items.length" class="text-xs text-muted">還沒有留言。</p>
      <div v-if="auth.can('reviewer')" class="flex gap-2">
        <textarea v-model="text" rows="2" class="field flex-1" :placeholder="replyTo ? '回覆…' : '寫下留言（審閱意見、問題、待辦）'" @keydown.ctrl.enter="send" @keydown.meta.enter="send" />
        <div class="flex flex-col gap-1"><button class="btn !py-0.5 text-xs" :disabled="!text.trim()" @click="send">送出</button>
          <button v-if="replyTo" class="text-xs text-muted" @click="replyTo = null">取消回覆</button></div>
      </div>
      <p v-else class="text-xs text-muted">你的角色只能閱讀留言。</p>
      <p v-if="err" class="text-xs text-danger">{{ err }}</p>
    </div>
  </div>
</template>
