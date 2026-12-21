<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '@/services/api'
import { useWorkspace } from '@/stores/workspace'
import { useAgentDock } from '@/stores/agentDock'
import { useAgentRun, type AgentResponse, type TimelineRow } from '@/composables/useAgentRun'
import AgentTimeline from '@/components/agent/AgentTimeline.vue'
import ArtifactList from '@/components/agent/ArtifactList.vue'
import MarkdownText from '@/components/agent/MarkdownText.vue'
import Notice from '@/components/common/Notice.vue'
import AddToCase from '@/components/case/AddToCase.vue'
import AgentBadge from '@/components/agent/AgentBadge.vue'
import CitationList from '@/components/agent/CitationList.vue'
import CodeDraftCard from '@/components/agent/CodeDraftCard.vue'
import { AGENTS, TOOL_LABEL, type AgentCode, type AskContext } from '@/agents/roster'

/** Chat with the agent — lives inside the floating panel, so it is available on every page. */
interface Conv { id: string; title: string; dataset_id: string | null; updated_at: string }
interface Msg { id: string; role: 'user' | 'assistant'; content: string; run_id: string | null; payload: AgentResponse | Record<string, never>; created_at: string }
interface Run { id: string; status: string }
interface Status { provider: string; model: string; mode: 'llm' | 'rules'; llm: { reachable: boolean; detail: string | null } }
interface RunDetail { id: string; trace_id: string; model_provider: string; model_name: string; usage: { llm_calls: number; tool_calls: number; tokens: number }
  timeline: TimelineRow[]
  tool_calls: { step_id: string; tool: string; status: string; latency_ms: number; error: string | null; args: Record<string, unknown> }[]
  llm_calls: { node: string; prompt_tokens: number; completion_tokens: number; latency_ms: number; status: string }[] }

const ws = useWorkspace()
const dock = useAgentDock()
const route = useRoute()
const status = ref<Status | null>(null)
const convs = ref<Conv[]>([])
const convId = ref<string | null>(null)
const messages = ref<Msg[]>([])
const input = ref('')
const err = ref<string | null>(null)
const sending = ref(false)
const details = ref<Record<string, RunDetail | 'loading'>>({})
/** Progress timelines kept after a run finishes, so the answer can still show its steps (collapsed). */
const timelines = ref<Record<string, TimelineRow[]>>({})
const thread = ref<HTMLElement | null>(null)
const box = ref<HTMLTextAreaElement | null>(null)

const run = useAgentRun(async v => {
  if (v.runId && v.timeline.length) timelines.value[v.runId] = v.timeline.map(r => ({ ...r }))
  if (v.status === 'waiting_approval') {
    if (!dock.open) dock.attention = 'approval'
    return
  }
  await loadConversation()
  run.reset()
  if (!dock.open) dock.attention = 'unread'
  await ws.refreshAfterChange().catch(() => {})
})
const live = run.view
const busy = computed(() => ['running', 'waiting_approval'].includes(live.status))
watch(busy, b => { dock.busy = b }, { immediate: true })

const EXAMPLES = ['你可以做哪些事情？', '幫我分析這份資料', '各類別的數量和平均值是多少？', 'p 值是什麼意思？', '我的模型為什麼不準？']

onMounted(async () => {
  status.value = await api.get<Status>('/agent/status').catch(() => null)
  await loadConversations()
})
watch(() => ws.datasetId, loadConversations)
watch(() => dock.open, o => { if (o) { scrollDown(); nextTick(() => box.value?.focus()) } })
watch(() => dock.pendingPrompt, p => { if (p) { const ctx = dock.pendingContext ?? undefined; dock.pendingPrompt = null; dock.pendingContext = null; void send(p, ctx) } })

async function loadConversations() {
  if (!ws.datasetId) { convs.value = []; messages.value = []; return }
  convs.value = await api.get<Conv[]>('/conversations', { dataset_id: ws.datasetId }).catch(() => [])
  if (!convs.value.find(c => c.id === convId.value)) convId.value = convs.value[0]?.id ?? null
  await loadConversation()
}

async function loadConversation() {
  run.detach()
  if (!convId.value) { messages.value = []; return }
  const c = await api.get<{ messages: Msg[]; runs: Run[] }>(`/conversations/${convId.value}`)
  messages.value = c.messages
  const active = [...c.runs].reverse().find(r => ['queued', 'running', 'waiting_approval'].includes(r.status))
  if (active) run.attach(active.id) // re-attach after reload / reconnect: events replay from sequence 1
  scrollDown()
}

async function newConversation() {
  const c = await api.post<Conv>('/conversations', { dataset_id: ws.datasetId })
  convs.value.unshift(c)
  convId.value = c.id
  run.reset()
  messages.value = []
}

async function onSelectConv(e: Event) {
  convId.value = (e.target as HTMLSelectElement).value
  run.reset()
  await loadConversation()
}

async function deleteConv() {
  const c = convs.value.find(x => x.id === convId.value)
  if (!c || !confirm(`刪除對話「${c.title}」？已產生的圖表、查詢與實驗會保留。`)) return
  try { await api.del(`/conversations/${c.id}`); convId.value = null; await loadConversations() } catch (e) { err.value = (e as Error).message }
}

async function send(text?: string, ctx?: AskContext) {
  const content = (text ?? input.value).trim()
  if (!content || sending.value || busy.value) return
  if (!ws.datasetId) { err.value = '請先在上方選擇或上傳資料集。'; return }
  err.value = null
  sending.value = true
  try {
    if (!convId.value) await newConversation()
    const page = { route: route.path, label: String(route.meta.label ?? ''), ...(ctx ?? {}) }
    const r = await api.post<{ agent_run_id: string; message_id: string }>(`/conversations/${convId.value}/messages`,
      { content, dataset_id: ws.datasetId, version_id: ws.versionId, page })
    messages.value.push({ id: r.message_id, role: 'user', content, run_id: r.agent_run_id, payload: {}, created_at: new Date().toISOString() })
    input.value = ''
    run.attach(r.agent_run_id)
    scrollDown()
    convs.value = await api.get<Conv[]>('/conversations', { dataset_id: ws.datasetId })
  } catch (e) { err.value = (e as Error).message } finally { sending.value = false }
}

async function decide(approved: boolean) {
  if (!live.runId) return
  try {
    await api.post(`/agent-runs/${live.runId}/approve`, { approved })
    run.attach(live.runId) // replay from the start so the view is rebuilt consistently after the decision
  } catch (e) { err.value = (e as Error).message }
}

async function cancel() {
  if (!live.runId) return
  try { await api.post(`/agent-runs/${live.runId}/cancel`) } catch (e) { err.value = (e as Error).message }
}

async function toggleDetail(runId: string | null) {
  if (!runId) return
  if (details.value[runId]) { delete details.value[runId]; return }
  details.value[runId] = 'loading'
  try {
    const d = await api.get<RunDetail>(`/agent-runs/${runId}`)
    details.value[runId] = d
    if (d.timeline?.length) timelines.value[runId] = d.timeline
  } catch { delete details.value[runId] }
}

function scrollDown() { nextTick(() => thread.value?.scrollTo({ top: thread.value.scrollHeight, behavior: 'smooth' })) }
watch(() => [live.text.length, live.status, live.timeline.length], scrollDown)

const STEP_ICON: Record<string, string> = { pending: '○', running: '◐', completed: '●', failed: '✕', rejected: '⊘', skipped: '–' }
const stepClass = (s: string) => ({ completed: 'text-ok', failed: 'text-danger', rejected: 'text-danger', running: 'text-evidence', skipped: 'text-muted' }[s] ?? 'text-muted')
const approvalRows = computed(() => Object.entries(live.approval?.summary ?? {}).filter(([k]) => !['title', 'effect'].includes(k)))
const show = (v: unknown) => (typeof v === 'object' && v !== null ? JSON.stringify(v) : String(v))
const asDetail = (d: RunDetail | 'loading' | undefined) => (d && d !== 'loading' ? d : null)
const agentsOf = (m: Msg) => ('agents' in m.payload && m.payload.agents?.length ? m.payload.agents : 'agent' in m.payload && m.payload.agent ? [m.payload.agent] : [])
const FIX_LABEL: Record<string, string> = { UNGROUNDED_NUMBER: '有數字無法核對', NO_SOURCE: '補上「一般知識」標註', MUST_MENTION_ADDED: '補上必要提醒', ZH_CONVERTED: '轉成繁體中文' }
const fixesOf = (m: Msg) => ('review' in m.payload && m.payload.review?.fixes?.length ? [...new Set(m.payload.review.fixes.map(f => FIX_LABEL[f.code] ?? f.code))] : [])
const agentName = (a?: string | null) => (a && a in AGENTS ? AGENTS[a as AgentCode].name : '')
</script>

<template>
  <div class="flex h-full min-h-0 flex-col">
    <!-- header: conversations + model status -->
    <div class="flex items-center gap-2 border-b border-line px-3 py-2">
      <select class="field min-w-0 flex-1 text-xs" :value="convId ?? ''" :disabled="!convs.length" aria-label="對話" @change="onSelectConv">
        <option v-if="!convs.length" value="">還沒有對話</option>
        <option v-for="c in convs" :key="c.id" :value="c.id">{{ c.title }}</option>
      </select>
      <button class="btn !px-2 !py-1 text-xs" :disabled="!ws.datasetId || busy" title="新對話" @click="newConversation">＋ 新對話</button>
      <button v-if="convId" class="px-1 text-xs text-muted hover:text-danger" title="刪除這個對話" aria-label="刪除這個對話" @click="deleteConv">✕</button>
    </div>
    <div class="flex items-center gap-2 border-b border-line/60 px-3 py-1.5 text-[11px] text-muted">
      <span v-if="status" :class="status.mode === 'llm' ? 'text-ok' : 'text-evidence'">● {{ status.mode === 'llm' ? `${status.provider} · ${status.model}` : '規則模式' }}</span>
      <span class="ml-auto truncate">{{ ws.dataset?.name ?? '未選資料集' }}<template v-if="ws.version"> · v{{ ws.version.version_number }}</template> · 在「{{ route.meta.label }}」</span>
    </div>

    <div ref="thread" class="min-h-0 flex-1 space-y-4 overflow-y-auto px-4 py-4">
      <Notice v-if="status && status.mode === 'rules'" kind="warning" class="text-xs">
        {{ status.provider === 'none' ? '沒有設定語言模型，以規則模式運作：能查平台文件、做統計檢定、執行你給的 SQL、訓練與診斷模型；寫 SQL／Python 與完整解說需要語言模型。' : `${status.llm.detail ?? '語言模型無法連線'}，先以規則模式運作。` }}
      </Notice>

      <div v-if="!ws.datasetId" class="mt-6 text-center text-sm text-muted">先在上方選擇或上傳資料集，我才知道要看哪份資料。</div>
      <div v-else-if="!messages.length && !busy" class="mt-4 text-center">
        <p class="text-sm">嗨！我可以幫你分析 <span class="font-mono text-evidence">{{ ws.dataset?.name }}</span>。</p>
        <p class="mt-1 text-xs text-muted">我背後有 6 位專家，會依你的問題自動分派；數字都來自實際計算，修改資料或訓練模型前會先問你。</p>
        <div class="mt-3 flex flex-wrap justify-center gap-1"><AgentBadge v-for="(_, k) in AGENTS" :key="k" :agent="k" /></div>
        <div class="mt-4 flex flex-wrap justify-center gap-1.5">
          <button v-for="ex in EXAMPLES" :key="ex" class="chip hover:!border-evidence hover:!text-evidence" @click="send(ex)">{{ ex }}</button>
        </div>
      </div>

      <template v-for="m in messages" :key="m.id">
        <div v-if="m.role === 'user'" class="flex justify-end">
          <p class="max-w-[85%] whitespace-pre-wrap rounded-lg bg-raised px-3 py-2 text-[13.5px]">{{ m.content }}</p>
        </div>
        <article v-else class="text-[13.5px]">
          <div v-if="agentsOf(m).length || fixesOf(m).length" class="mb-1.5 flex flex-wrap items-center gap-1.5">
            <AgentBadge v-for="a in agentsOf(m)" :key="a" :agent="a" />
            <span v-if="'handoffs' in m.payload && m.payload.handoffs?.length" class="text-[11px] text-muted">
              {{ m.payload.handoffs.map(h => `${agentName(h.from)} → ${agentName(h.to)}`).join('、') }}</span>
            <span v-if="fixesOf(m).length" class="chip !py-0 text-[10.5px]" :title="fixesOf(m).join('、')">✍ 已校正</span>
          </div>
          <MarkdownText :text="m.content" />
          <CitationList v-if="'citations' in m.payload && m.payload.citations?.length" :citations="m.payload.citations" />
          <template v-if="'code_drafts' in m.payload"><CodeDraftCard v-for="(d, i) in m.payload.code_drafts ?? []" :key="i" :draft="d" /></template>
          <ul v-if="'reflection' in m.payload && m.payload.reflection?.must_mention?.length" class="mt-2 space-y-1 border-l-2 border-evidence/60 pl-3 text-xs">
            <li class="text-muted">可靠性檢查提醒</li>
            <li v-for="n in m.payload.reflection.must_mention" :key="n" class="text-fg/85">{{ n }}</li>
          </ul>
          <ArtifactList v-if="'artifacts' in m.payload" :artifacts="m.payload.artifacts ?? []" />
          <AgentTimeline v-if="m.run_id && timelines[m.run_id]" :rows="timelines[m.run_id]" class="mt-2" />
          <div class="mt-1.5 flex flex-wrap gap-2 text-[11px] text-muted">
            <span v-if="'plan' in m.payload && m.payload.plan?.steps?.length">
              {{ m.payload.plan.steps.map(s => `${STEP_ICON[s.status] ?? '·'} ${TOOL_LABEL[s.tool] ?? s.tool}`).join('　') }}
            </span>
            <button class="hover:text-fg" :aria-expanded="!!(m.run_id && details[m.run_id])" @click="toggleDetail(m.run_id)">執行紀錄</button>
            <AddToCase v-if="m.role === 'assistant' && m.run_id" source-type="agent_run" :source-id="m.run_id" label="證據" />
          </div>
          <div v-if="m.run_id && details[m.run_id]" class="mt-2 rounded border border-line/70 bg-ink/60 p-2.5 text-xs">
            <p v-if="details[m.run_id] === 'loading'" class="text-muted">載入中…</p>
            <template v-else-if="asDetail(details[m.run_id])">
              <p class="font-mono text-[11px] text-muted">{{ asDetail(details[m.run_id])!.model_provider }} / {{ asDetail(details[m.run_id])!.model_name }} · trace {{ asDetail(details[m.run_id])!.trace_id }}</p>
              <p class="mt-1">工具 {{ asDetail(details[m.run_id])!.usage.tool_calls }} · LLM {{ asDetail(details[m.run_id])!.usage.llm_calls }} · {{ asDetail(details[m.run_id])!.usage.tokens.toLocaleString() }} tokens</p>
              <ul class="mt-1.5 space-y-1">
                <li v-for="t in asDetail(details[m.run_id])!.tool_calls" :key="t.step_id + t.tool" class="flex justify-between gap-2">
                  <span class="truncate font-mono" :title="JSON.stringify(t.args)">{{ t.tool }}<span v-if="t.error" class="text-danger"> — {{ t.error }}</span></span>
                  <span class="num shrink-0" :class="stepClass(t.status)">{{ t.latency_ms }} ms</span>
                </li>
              </ul>
            </template>
          </div>
        </article>
      </template>

      <article v-if="live.runId && live.status !== 'idle' && live.status !== 'completed' && live.status !== 'cancelled'" class="text-[13.5px]" aria-live="polite">
        <AgentBadge v-if="live.agent" :agent="live.agent" live class="mb-1.5" />
        <AgentTimeline v-if="live.timeline.length" :rows="live.timeline" live :failed="live.status === 'failed'" class="mb-2" />
        <p v-else-if="live.status === 'running' && !live.text" class="text-xs text-muted">思考中…</p>

        <div v-if="live.approval" class="rounded border border-evidence/60 bg-evidence-soft p-3" role="alertdialog" aria-label="需要你的核准">
          <p class="font-medium text-evidence">{{ live.approval.summary.title ?? live.approval.tool }}<span v-if="live.approval.agent" class="ml-1 text-xs font-normal text-muted">（{{ agentName(live.approval.agent) || live.approval.agent }} 提出）</span></p>
          <p v-if="live.approval.summary.effect" class="mt-1 text-xs">{{ live.approval.summary.effect }}</p>
          <dl class="mt-2 grid grid-cols-[6.5rem_1fr] gap-x-2 gap-y-0.5 text-xs">
            <template v-for="[k, v] in approvalRows" :key="k"><dt class="text-muted">{{ k }}</dt><dd class="truncate font-mono" :title="show(v)">{{ show(v) }}</dd></template>
          </dl>
          <div class="mt-2.5 flex gap-2">
            <button class="btn btn-primary !py-1 text-xs" @click="decide(true)">核准並執行</button>
            <button class="btn !py-1 text-xs" @click="decide(false)">拒絕</button>
          </div>
        </div>

        <MarkdownText v-if="live.text" :text="live.text" />
        <ArtifactList v-if="live.artifacts.length && !live.text" :artifacts="live.artifacts" />
        <Notice v-if="live.error" kind="error" class="mt-2 text-xs">{{ live.error }}</Notice>
      </article>
    </div>

    <form class="border-t border-line p-2.5" @submit.prevent="send()">
      <Notice v-if="err" kind="error" class="mb-2 text-xs">{{ err }}</Notice>
      <div class="flex items-end gap-2">
        <textarea ref="box" v-model="input" rows="2" class="field min-h-[2.6rem] flex-1 resize-none text-[13px]"
                  :placeholder="ws.datasetId ? '問我問題…  Enter 送出，Shift+Enter 換行' : '先選擇資料集'"
                  aria-label="訊息" :disabled="busy || !ws.datasetId" @keydown.enter.exact.prevent="send()" />
        <button v-if="busy" type="button" class="btn btn-danger" @click="cancel">停止</button>
        <button v-else class="btn btn-primary" :disabled="!input.trim() || sending || !ws.datasetId">送出</button>
      </div>
    </form>
  </div>
</template>
