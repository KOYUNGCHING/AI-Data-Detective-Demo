<script setup lang="ts">
import { useWorkspace } from '@/stores/workspace'
const ws = useWorkspace()
</script>

<template>
  <slot v-if="ws.datasetId && ws.versionId" />
  <div v-else-if="ws.loading" class="text-muted">載入中…</div>
  <div v-else class="panel mx-auto mt-10 max-w-lg p-8 text-center">
    <h2>先上傳一份資料</h2>
    <p class="mt-2 text-muted">這個頁面需要一個資料集。支援 CSV、XLSX、Parquet；原始檔會保持不變，所有清理都會產生新版本。</p>
    <RouterLink to="/data" class="btn btn-primary mt-5">上傳資料集</RouterLink>
  </div>
</template>
