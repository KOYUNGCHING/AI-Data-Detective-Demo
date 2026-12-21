<script setup lang="ts">
import { ref } from 'vue'
import { useWorkspace } from '@/stores/workspace'

const ws = useWorkspace()
const busy = ref<string | null>(null)
async function activate(id: string) {
  busy.value = id
  try { await ws.activateVersion(id) } finally { busy.value = null }
}
</script>

<template>
  <ol class="relative ml-1.5 border-l border-line">
    <li v-for="v in [...ws.versions].reverse()" :key="v.id" class="relative pb-3 pl-5 last:pb-0">
      <span class="absolute -left-[5px] top-1.5 h-2.5 w-2.5 rounded-full border"
            :class="v.id === ws.dataset?.active_version_id ? 'border-evidence bg-evidence' : 'border-line bg-ink'" aria-hidden="true" />
      <div class="flex flex-wrap items-baseline gap-x-2">
        <button class="font-medium hover:text-evidence" :class="v.id === ws.versionId ? 'text-evidence' : ''" @click="ws.versionId = v.id">
          v{{ v.version_number }} · {{ v.label }}
        </button>
        <span class="num text-xs text-muted">{{ v.row_count.toLocaleString() }} 列 × {{ v.column_count }} 欄</span>
      </div>
      <p v-if="v.operation" class="text-xs text-muted">影響 {{ v.operation.affected_rows.toLocaleString() }} 列</p>
      <button v-if="v.id !== ws.dataset?.active_version_id" class="mt-0.5 text-xs text-data hover:underline" :disabled="busy === v.id" @click="activate(v.id)">
        設為使用中版本
      </button>
      <span v-else class="text-xs text-evidence">使用中</span>
    </li>
  </ol>
</template>
