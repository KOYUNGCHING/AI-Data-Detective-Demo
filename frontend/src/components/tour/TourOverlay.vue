<script setup lang="ts">
// Spotlight tutorial overlay: dims everything except the highlighted element, shows a mission card next to it,
// and advances on "下一步", on a click inside the highlight, or when an expected element appears.
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useTour } from '@/stores/tour'
import { useInvestigation } from '@/stores/investigation'
import { useWorkspace } from '@/stores/workspace'

const tour = useTour()
const inv = useInvestigation()
const ws = useWorkspace()
const router = useRouter()
const route = useRoute()
const rect = ref<DOMRect | null>(null)
const missing = ref(false)
const blocked = ref<string | null>(null)
const PAD = 8
let ticker: number | undefined
let waitStart = 0

const sel = (t: string) => `[data-tour="${t}"]`
function find(t?: string): HTMLElement | null {
  if (!t) return null
  for (const el of Array.from(document.querySelectorAll<HTMLElement>(sel(t)))) {
    const r = el.getBoundingClientRect()
    if (r.width > 0 && r.height > 0) return el
  }
  return null
}

async function prepare() {
  rect.value = null; missing.value = false; blocked.value = null
  const st = tour.step
  if (!st) return
  if (tour.chapter?.needsCase && tour.index === 0) {
    const ok = await ensureCase()
    if (!ok) return
  }
  if (st.route) {
    const path = st.route === '/cases/current' ? `/cases/${inv.caseId}` : st.route
    if (route.path !== path) await router.push(path)
  }
  waitStart = Date.now()
  await nextTick()
  const el = find(st.target)
  el?.scrollIntoView({ block: 'center', behavior: 'smooth' })
}

async function ensureCase(): Promise<boolean> {
  if (!inv.cases.length) await inv.loadCases()
  const c = inv.cases.find(x => x.id === inv.caseId && x.template_id === 'taipei_rentals') ?? inv.cases.find(x => x.template_id === 'taipei_rentals')
  if (!c) { blocked.value = '這一關需要「台北租屋調查案」。請先完成關卡 2，或在「案件」頁開始這個範例。'; return false }
  if (inv.caseId !== c.id) await inv.selectCase(c.id)
  if (c.dataset_id && ws.datasetId !== c.dataset_id) await ws.selectDataset(c.dataset_id)
  await inv.loadCurrent()
  if (inv.current?.active_version_id) ws.versionId = inv.current.active_version_id
  return true
}

function tick() {
  const st = tour.step
  if (!st || blocked.value) return
  const el = find(st.target)
  rect.value = el ? el.getBoundingClientRect() : null
  missing.value = !!st.target && !el && Date.now() - waitStart > 6000
  if (st.advance === 'appear' && st.appear && find(st.appear)) tour.next()
}

function onClick(e: MouseEvent) {
  const st = tour.step
  if (!st || st.advance !== 'click' || !st.target) return
  const el = find(st.target)
  if (el && e.target instanceof Node && el.contains(e.target)) window.setTimeout(() => tour.next(), 350) // let the app handle the click first
}
function onKey(e: KeyboardEvent) {
  if (!tour.active) return
  if (e.key === 'Escape') tour.exit()
  if (e.key === 'ArrowRight' && tour.step?.advance === 'next') tour.next()
  if (e.key === 'ArrowLeft') tour.prev()
}

watch(() => [tour.chapterId, tour.index], prepare)
onMounted(() => {
  ticker = window.setInterval(tick, 150)
  document.addEventListener('click', onClick, true)
  document.addEventListener('keydown', onKey)
})
onBeforeUnmount(() => { clearInterval(ticker); document.removeEventListener('click', onClick, true); document.removeEventListener('keydown', onKey) })

// four dimming panels around the hole, so only the highlighted element can be clicked
const hole = computed(() => rect.value ? {
  top: Math.max(0, rect.value.top - PAD), left: Math.max(0, rect.value.left - PAD),
  width: rect.value.width + 2 * PAD, height: rect.value.height + 2 * PAD,
} : null)
const panels = computed(() => {
  const h = hole.value
  if (!h) return [{ top: 0, left: 0, width: '100vw', height: '100vh' }]
  return [
    { top: 0, left: 0, width: '100vw', height: `${h.top}px` },
    { top: `${h.top + h.height}px`, left: 0, width: '100vw', height: `calc(100vh - ${h.top + h.height}px)` },
    { top: `${h.top}px`, left: 0, width: `${h.left}px`, height: `${h.height}px` },
    { top: `${h.top}px`, left: `${h.left + h.width}px`, width: `calc(100vw - ${h.left + h.width}px)`, height: `${h.height}px` },
  ]
})
const CARD_W = 360
const card = computed(() => {
  const h = hole.value
  const vw = window.innerWidth, vh = window.innerHeight
  if (!h) return { top: `${vh / 2 - 140}px`, left: `${vw / 2 - CARD_W / 2}px` }
  const below = h.top + h.height + 12
  const top = below + 230 < vh ? below : Math.max(12, h.top - 242)
  const sideFits = top < 12 || (below + 230 >= vh && h.top < 254)
  if (sideFits) { // tall target: put the card beside it
    const left = h.left + h.width + 12 + CARD_W < vw ? h.left + h.width + 12 : Math.max(12, h.left - CARD_W - 12)
    return { top: `${Math.min(vh - 260, Math.max(12, h.top))}px`, left: `${left}px` }
  }
  return { top: `${top}px`, left: `${Math.min(vw - CARD_W - 12, Math.max(12, h.left))}px` }
})
const progress = computed(() => tour.chapter ? (tour.index + 1) / tour.chapter.steps.length : 0)
function md(s: string) {
  const esc = s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  return esc.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/`(.+?)`/g, '<code>$1</code>')
    .split('\n').map(l => l.startsWith('- ') ? `<li>${l.slice(2)}</li>` : l ? `<p>${l}</p>` : '').join('')
}
function goMap() { tour.celebrate = null; router.push('/tutorial') }
function goNext() { const n = tour.nextChapter(); tour.celebrate = null; if (n) tour.start(n.id) }
</script>

<template>
  <div v-if="tour.active" class="tour-root" aria-live="polite">
    <div v-for="(p, i) in panels" :key="i" class="tour-dim" :style="p" @click.stop.prevent />
    <div v-if="hole" class="tour-ring" :class="{ pulse: tour.step?.advance !== 'next' }" :style="{ top: `${hole.top}px`, left: `${hole.left}px`, width: `${hole.width}px`, height: `${hole.height}px` }" />
    <section class="tour-card panel" :style="{ ...card, width: `${CARD_W}px` }" role="dialog" :aria-label="tour.step?.title">
      <div class="flex items-center gap-2 text-xs text-muted">
        <span>{{ tour.chapter?.icon }} {{ tour.chapter?.title }}</span>
        <span class="ml-auto num">{{ tour.index + 1 }} / {{ tour.chapter?.steps.length }}</span>
      </div>
      <div class="mt-1.5 h-1.5 overflow-hidden rounded-full bg-raised"><div class="h-full rounded-full bg-evidence transition-all" :style="{ width: `${progress * 100}%` }" /></div>
      <h3 class="mt-3 text-[15px]">{{ tour.step?.title }}</h3>
      <div v-if="blocked" class="mt-2 text-sm text-evidence">{{ blocked }}</div>
      <template v-else>
        <div v-if="tour.step?.body" class="tour-body mt-1.5 text-sm text-fg/90" v-html="md(tour.step.body)" />
        <p v-if="tour.step?.advance !== 'next' && tour.step?.task" class="mt-3 rounded border border-evidence/50 bg-evidence-soft px-2.5 py-1.5 text-sm text-evidence">
          {{ tour.step.advance === 'click' ? '👉 任務：' : '⏳ ' }}{{ tour.step.task }}</p>
        <p v-if="missing" class="mt-2 text-xs text-muted">畫面上找不到要標示的元素（可能這一步已經做過，或頁面還在載入）。可以按「跳過這一步」。</p>
      </template>
      <div class="mt-4 flex items-center gap-2">
        <button class="btn !py-0.5 text-xs" :disabled="tour.index === 0" @click="tour.prev()">上一步</button>
        <button class="text-xs text-muted hover:text-fg" @click="tour.exit()">離開</button>
        <button v-if="tour.step?.advance !== 'next' || blocked" class="ml-auto text-xs text-muted underline hover:text-fg" @click="blocked ? tour.exit() : tour.next()">{{ blocked ? '回到關卡地圖' : '跳過這一步' }}</button>
        <button v-else class="btn btn-primary ml-auto !py-0.5 text-xs" @click="tour.next()">{{ tour.index === (tour.chapter?.steps.length ?? 1) - 1 ? '完成關卡 ✓' : '下一步 →' }}</button>
      </div>
    </section>
  </div>
  <div v-else-if="tour.celebrate" class="tour-root">
    <div class="tour-dim" style="top:0;left:0;width:100vw;height:100vh" />
    <section class="tour-card panel celebrate text-center" style="top: 22vh; left: calc(50vw - 190px); width: 380px" role="dialog" aria-label="關卡完成">
      <div class="confetti" aria-hidden="true"><span v-for="i in 18" :key="i" :style="{ left: `${(i * 37) % 100}%`, animationDelay: `${(i % 6) * 0.12}s`, background: ['var(--chart-1)', 'var(--chart-4)', 'var(--chart-3)', 'var(--chart-2)'][i % 4] }" /></div>
      <p class="text-4xl">{{ tour.celebrate.icon }}</p>
      <h2 class="mt-2">關卡完成！</h2>
      <p class="mt-1 text-sm text-muted">{{ tour.celebrate.title }}</p>
      <p class="mt-3 text-lg text-evidence">+{{ tour.celebrate.xp }} XP</p>
      <p class="mt-1 text-sm">獲得徽章「<strong>{{ tour.celebrate.badge }}</strong>」</p>
      <p class="mt-1 text-xs text-muted">累積 {{ tour.xp }} / {{ tour.totalXp }} XP · 偵探等級 {{ tour.level }}</p>
      <div class="mt-5 flex justify-center gap-2">
        <button class="btn" @click="goMap">關卡地圖</button>
        <button v-if="tour.nextChapter()" class="btn btn-primary" @click="goNext">下一關 →</button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.tour-root { position: fixed; inset: 0; z-index: 80; pointer-events: none; }
.tour-dim { position: fixed; background: var(--overlay); pointer-events: auto; }
.tour-ring { position: fixed; border: 2px solid var(--color-evidence); border-radius: 8px; box-shadow: 0 0 0 4px var(--color-evidence-soft); pointer-events: none; transition: all .15s ease; }
.tour-ring.pulse { animation: pulse 1.4s ease-in-out infinite; }
@keyframes pulse { 0%, 100% { box-shadow: 0 0 0 4px var(--color-evidence-soft); } 50% { box-shadow: 0 0 0 10px transparent; } }
.tour-card { position: fixed; pointer-events: auto; padding: 14px 16px; box-shadow: 0 18px 50px var(--shadow); border-color: var(--color-evidence); }
.tour-body :deep(p) { margin-top: .35rem; }
.tour-body :deep(li) { margin-left: 1.1rem; list-style: disc; }
.tour-body :deep(code) { font-family: var(--font-mono); background: var(--color-raised); padding: 0 .25rem; border-radius: 3px; }
.celebrate { overflow: hidden; }
.confetti { position: absolute; inset: 0; pointer-events: none; }
.confetti span { position: absolute; top: -10px; width: 7px; height: 12px; border-radius: 2px; animation: fall 1.6s ease-in forwards; }
@keyframes fall { to { transform: translateY(420px) rotate(540deg); opacity: 0; } }
@media (prefers-reduced-motion: reduce) { .tour-ring.pulse, .confetti span { animation: none; } }
</style>
