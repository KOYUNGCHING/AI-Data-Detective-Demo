import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import { CHAPTERS, TOTAL_XP, type Chapter } from '@/tour/chapters'

const KEY = 'add.tour'
function load(): { completed: string[] } {
  try { return JSON.parse(localStorage.getItem(KEY) ?? '{"completed":[]}') } catch { return { completed: [] } }
}

/** Tutorial progress (chapters, current step, XP and badges), kept per browser. */
export const useTour = defineStore('tour', () => {
  const completed = ref<string[]>(load().completed ?? [])
  const chapterId = ref<string | null>(null)
  const index = ref(0)
  const celebrate = ref<Chapter | null>(null)
  watch(completed, v => { try { localStorage.setItem(KEY, JSON.stringify({ completed: v })) } catch { /* ignore */ } }, { deep: true })

  const chapter = computed(() => CHAPTERS.find(c => c.id === chapterId.value) ?? null)
  const step = computed(() => chapter.value?.steps[index.value] ?? null)
  const active = computed(() => !!step.value)
  const xp = computed(() => CHAPTERS.filter(c => completed.value.includes(c.id)).reduce((s, c) => s + c.xp, 0))
  const level = computed(() => Math.min(5, 1 + Math.floor(xp.value / 180)))

  function unlocked(id: string) {
    const i = CHAPTERS.findIndex(c => c.id === id)
    return i <= 0 || completed.value.includes(CHAPTERS[i - 1].id) || completed.value.includes(id)
  }
  function start(id: string) { chapterId.value = id; index.value = 0; celebrate.value = null }
  function next() {
    if (!chapter.value) return
    if (index.value < chapter.value.steps.length - 1) index.value += 1
    else finish()
  }
  function prev() { if (index.value > 0) index.value -= 1 }
  function finish() {
    const c = chapter.value
    if (c && !completed.value.includes(c.id)) completed.value.push(c.id)
    celebrate.value = c
    chapterId.value = null
    index.value = 0
  }
  function exit() { chapterId.value = null; index.value = 0 }
  function nextChapter(): Chapter | null {
    const i = CHAPTERS.findIndex(c => c.id === celebrate.value?.id)
    return i >= 0 ? CHAPTERS[i + 1] ?? null : null
  }
  function reset() { completed.value = [] }

  return { completed, chapterId, index, chapter, step, active, celebrate, xp, level, totalXp: TOTAL_XP, unlocked, start, next, prev, finish, exit, nextChapter, reset }
})
