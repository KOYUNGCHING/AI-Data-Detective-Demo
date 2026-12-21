// Live view of one agent run over SSE (SRS §33): ordered, de-duplicated, auto-reconnecting via Last-Event-ID.
import { onBeforeUnmount, reactive } from 'vue'
import { api } from '@/services/api'

export interface PlanStep { id: string; tool: string; purpose?: string; status: string; args?: Record<string, unknown>; error?: string | null }
export interface Approval { step_id: string; tool: string; args: Record<string, unknown>; summary: Record<string, unknown>; side_effect: string; agent?: string }
export interface Artifact { type: 'chart' | 'table' | 'experiment' | 'stat' | 'version' | 'feature_proposals' | 'feature_set' | 'diagnosis' | 'automl_plan' | 'python_run'; [k: string]: any }
export interface AgentResponse {
  text: string
  artifacts: Artifact[]
  plan: { intent?: string; goal?: string; source?: string; clarification?: string | null; steps: PlanStep[] } | null
  reflection: { decision: string; checks: { name: string; passed: boolean; detail: string }[]; must_mention: string[] } | null
  groundedness?: { numbers: number; supported: number; score: number | null }
  agent?: string
  agents?: string[]
  handoffs?: { from: string; to: string; reason: string }[]
  citations?: Citation[]
  code_drafts?: CodeDraft[]
  diagnosis_id?: string | null
  review?: { passed: boolean; fixes: { code: string; agent?: string }[]; rewrites: number } | null
}

export interface Citation { chunk_id: string; doc: string; title: string; section: string; page: string | null; text?: string }
export interface CodeDraft { language: 'sql' | 'python'; code: string; explanation: string; run: boolean }

/** One LangGraph node run in the progress timeline (backend: agents/progress.py). */
export interface TimelineRow {
  span_id: string; node: string; label: string; detail: string
  status: 'running' | 'completed' | 'failed' | 'waiting'; ts?: number; duration_ms?: number
}

export interface RunView {
  runId: string | null
  status: 'idle' | 'running' | 'waiting_approval' | 'completed' | 'failed' | 'cancelled'
  plan: AgentResponse['plan']
  steps: Record<string, PlanStep>
  progress: string
  text: string
  artifacts: Artifact[]
  approval: Approval | null
  timeline: TimelineRow[]
  reflection: AgentResponse['reflection']
  response: AgentResponse | null
  agent: string | null
  handoffs: { from: string; to: string; reason: string }[]
  citations: Citation[]
  codeDrafts: CodeDraft[]
  error: string | null
  lastSeq: number
  reconnects: number
}

const EVENTS = ['run_started', 'plan_created', 'tool_started', 'tool_progress', 'tool_completed', 'artifact_created', 'approval_required',
  'approval_resolved', 'message_delta', 'reflection_completed', 'run_completed', 'run_failed', 'node_started', 'node_completed',
  'agent_selected', 'handoff', 'citation', 'code_draft', 'diagnosis', 'review_completed', 'stream_end'] as const

export function useAgentRun(onFinished?: (v: RunView) => void) {
  const view = reactive<RunView>(blank())
  let es: EventSource | null = null

  function blank(): RunView {
    return { runId: null, status: 'idle', plan: null, steps: {}, progress: '', text: '', artifacts: [], approval: null, timeline: [], reflection: null,
      response: null, agent: null, handoffs: [], citations: [], codeDrafts: [], error: null, lastSeq: 0, reconnects: 0 }
  }

  function handle(name: string, data: any) {
    switch (name) {
      case 'run_started': view.status = 'running'; break
      case 'plan_created':
        view.plan = data.plan
        view.steps = Object.fromEntries((data.plan.steps ?? []).map((s: PlanStep) => [s.id, { ...s }]))
        break
      case 'tool_started':
        if (view.steps[data.step_id]) view.steps[data.step_id].status = 'running'
        view.progress = ''
        break
      case 'tool_progress': {
        view.progress = data.message
        const row = [...view.timeline].reverse().find(r => r.status === 'running')
        if (row) row.detail = data.message // e.g. "SQL 嘗試 1: SELECT …" shows on the running row
        break
      }
      case 'node_started':
        view.timeline.push({ span_id: data.span_id, node: data.node, label: data.label, detail: data.detail, status: 'running', ts: data.ts })
        break
      case 'node_completed': {
        const row = view.timeline.find(r => r.span_id === data.span_id)
        if (row) Object.assign(row, { status: data.status, detail: data.detail, duration_ms: data.duration_ms })
        break
      }
      case 'tool_completed':
        if (view.steps[data.step_id]) { view.steps[data.step_id].status = data.status; view.steps[data.step_id].error = data.error ?? null }
        view.progress = ''
        break
      case 'artifact_created': view.artifacts.push(data); break
      case 'approval_required': view.status = 'waiting_approval'; view.approval = data.approval; break
      case 'approval_resolved':
        view.status = 'running'
        view.approval = null
        if (!data.approved) Object.values(view.steps).forEach(s => { if (s.status === 'pending') s.status = 'skipped' })
        break
      case 'message_delta': view.text += data.delta; break
      case 'reflection_completed': view.reflection = { decision: data.decision, checks: data.checks, must_mention: data.must_mention }; break
      case 'run_completed':
        view.status = data.status === 'cancelled' ? 'cancelled' : 'completed'
        view.response = data.response
        view.text = data.response?.text ?? view.text
        break
      case 'run_failed': view.status = 'failed'; view.error = data.error; break
      case 'agent_selected': view.agent = data.agent; break
      case 'handoff': view.handoffs.push(data); break
      case 'citation': view.citations.push(data); break
      case 'code_draft': view.codeDrafts.push(data); break
    }
  }

  function attach(runId: string) {
    detach()
    Object.assign(view, blank(), { runId, status: 'running' })
    es = new EventSource(api.url(`/agent-runs/${runId}/events`))
    for (const name of EVENTS) {
      es.addEventListener(name, (ev: MessageEvent) => {
        const seq = Number(ev.lastEventId || 0)
        if (name !== 'stream_end' && seq && seq <= view.lastSeq) return // duplicate after a reconnect
        if (seq) view.lastSeq = seq
        if (name === 'stream_end') { detach(); onFinished?.(view); return }
        try { handle(name, JSON.parse(ev.data)) } catch { /* ignore malformed event */ }
        if (name === 'approval_required') onFinished?.(view)
      })
    }
    es.onerror = () => { view.reconnects += 1 } // EventSource reconnects by itself and sends Last-Event-ID
  }

  function detach() { es?.close(); es = null }
  function reset() { detach(); Object.assign(view, blank()) }

  onBeforeUnmount(detach)
  return { view, attach, detach, reset }
}
