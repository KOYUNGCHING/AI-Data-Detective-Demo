<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'

const route = useRoute()
const plans: Record<string, { why: string; next: string[] }> = {
  features: {
    why: '特徵工程需要 Feature Registry 與 leakage 檢查才能安全使用，排在 Phase 5。目前的 ML 管線已在訓練 fold 內做插補、標準化與 one-hot 編碼。',
    next: ['Manual Builder：轉換、分箱、時間窗聚合', 'Feature Registry 與版本', 'Prediction-time availability 與 leakage 驗證', 'AI 特徵建議（需 Agent）'],
  },
  dashboard: {
    why: '每張圖表已有穩定 ID，並記錄來源 artifact、資料版本與時間；Dashboard 會在 Phase 9 把它們排版與儲存。',
    next: ['從 EDA / SQL / ML 加入圖表', '拖曳與縮放（GridStack）', '報告與 Workflow 匯出'],
  },
}
const plan = computed(() => plans[route.name as string])
</script>

<template>
  <div class="panel mx-auto mt-6 max-w-2xl p-7">
    <h2>{{ route.meta.label }} 尚未在 v0.1 開放</h2>
    <p class="mt-2 leading-relaxed text-fg/85">{{ plan?.why }}</p>
    <h3 class="mt-5 text-muted">規劃中的內容（{{ route.meta.planned }}）</h3>
    <ul class="mt-2 list-disc space-y-1 pl-5">
      <li v-for="n in plan?.next" :key="n">{{ n }}</li>
    </ul>
  </div>
</template>
