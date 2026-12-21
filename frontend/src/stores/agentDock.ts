import { defineStore } from 'pinia'
import { ref, watch } from 'vue'
import type { AskContext } from '@/agents/roster'

const KEY = 'add.agentDock'
const MARGIN = 16

interface Saved { right?: number; bottom?: number }

function readSaved(): Saved {
  try { return JSON.parse(localStorage.getItem(KEY) ?? '{}') } catch { return {} }
}

/**
 * The floating agent ("sprite") lives outside the router, so it is shared app state.
 * Position is stored as distance from the bottom-right corner, so the default spot
 * survives window resizes. Any page can open it or hand it a question with `ask()`.
 */
export const useAgentDock = defineStore('agentDock', () => {
  const saved = readSaved()
  const open = ref(false)
  const right = ref(saved.right ?? 24)
  const bottom = ref(saved.bottom ?? 24)
  /** A question queued by another page (「問 AI」 buttons, suggestion actions); the chat sends and clears it. */
  const pendingPrompt = ref<string | null>(null)
  /** Context sent with the queued question: which specialist, the editor's code and error, an experiment… */
  const pendingContext = ref<AskContext | null>(null)
  /** Code the assistant wrote, waiting to be put into the SQL / Python editor (the editor page picks it up). */
  const pendingCode = ref<{ language: 'sql' | 'python'; code: string } | null>(null)
  /** Set when a run finishes or needs approval while the panel is closed. */
  const attention = ref<'none' | 'unread' | 'approval'>('none')
  /** True while the agent is planning / running tools (drives the sprite's "thinking" look). */
  const busy = ref(false)

  watch([right, bottom], ([r, b]) => {
    try { localStorage.setItem(KEY, JSON.stringify({ right: r, bottom: b })) } catch { /* storage unavailable */ }
  })

  function clamp(size: number) {
    const maxR = Math.max(MARGIN, window.innerWidth - size - MARGIN)
    const maxB = Math.max(MARGIN, window.innerHeight - size - MARGIN)
    right.value = Math.min(Math.max(right.value, MARGIN), maxR)
    bottom.value = Math.min(Math.max(bottom.value, MARGIN), maxB)
  }

  function toggle(v?: boolean) {
    open.value = v ?? !open.value
    if (open.value) attention.value = 'none'
  }

  function ask(text: string, ctx?: AskContext) {
    pendingContext.value = ctx ?? null
    pendingPrompt.value = text
    toggle(true)
  }

  function sendToEditor(language: 'sql' | 'python', code: string) {
    pendingCode.value = { language, code }
  }

  function resetPosition() { right.value = 24; bottom.value = 24 }

  return { open, right, bottom, pendingPrompt, pendingContext, pendingCode, attention, busy, clamp, toggle, ask, sendToEditor, resetPosition }
})
