<script setup lang="ts">
import { useTour } from '@/stores/tour'
import { CHAPTERS } from '@/tour/chapters'

const tour = useTour()
function reset() { if (confirm('清除所有關卡進度與 XP？（不會刪除任何資料或案件）')) tour.reset() }
</script>

<template>
  <div class="mx-auto max-w-5xl space-y-5">
    <section class="panel flex flex-wrap items-center gap-5 p-5">
      <div class="text-4xl" aria-hidden="true">🕵️</div>
      <div class="mr-auto">
        <h2>偵探訓練營</h2>
        <p class="mt-1 text-sm text-muted">跟著每一關一步一步操作真正的平台：哪裡要點、按下去會出現什麼、那代表什麼。按 → 下一步、← 上一步、Esc 離開。</p>
      </div>
      <div class="min-w-[12rem]">
        <p class="text-xs text-muted">偵探等級 {{ tour.level }} · {{ tour.xp }} / {{ tour.totalXp }} XP</p>
        <div class="mt-1 h-2 overflow-hidden rounded-full bg-raised"><div class="h-full rounded-full bg-evidence" :style="{ width: `${(tour.xp / tour.totalXp) * 100}%` }" /></div>
      </div>
    </section>

    <ol class="grid gap-4 md:grid-cols-2">
      <li v-for="(c, i) in CHAPTERS" :key="c.id" class="panel flex gap-4 p-4" :class="tour.unlocked(c.id) ? '' : 'opacity-50'">
        <div class="flex h-12 w-12 shrink-0 items-center justify-center rounded-full border text-2xl"
             :class="tour.completed.includes(c.id) ? 'border-ok bg-ok/10' : 'border-line bg-raised'" aria-hidden="true">{{ tour.unlocked(c.id) ? c.icon : '🔒' }}</div>
        <div class="min-w-0 flex-1">
          <p class="font-medium">{{ c.title }}</p>
          <p class="text-sm text-muted">{{ c.subtitle }} · {{ c.steps.length }} 步 · {{ c.xp }} XP</p>
          <p v-if="tour.completed.includes(c.id)" class="mt-1 text-xs text-ok">✓ 已通關 · 徽章「{{ c.badge }}」</p>
          <p v-else-if="!tour.unlocked(c.id)" class="mt-1 text-xs text-muted">先完成 {{ CHAPTERS[i - 1]?.title }}</p>
        </div>
        <button class="btn self-center" :class="tour.completed.includes(c.id) ? '' : 'btn-primary'" :disabled="!tour.unlocked(c.id)" @click="tour.start(c.id)">
          {{ tour.completed.includes(c.id) ? '再玩一次' : '開始' }}</button>
      </li>
    </ol>

    <section class="panel p-5">
      <h2>徽章</h2>
      <div class="mt-3 flex flex-wrap gap-3">
        <span v-for="c in CHAPTERS" :key="c.id" class="chip !px-3 !py-1 text-sm" :class="tour.completed.includes(c.id) ? '!border-evidence text-evidence' : 'opacity-40'">{{ c.icon }} {{ c.badge }}</span>
      </div>
      <button class="mt-4 text-xs text-muted underline" @click="reset">重設進度</button>
    </section>
  </div>
</template>
