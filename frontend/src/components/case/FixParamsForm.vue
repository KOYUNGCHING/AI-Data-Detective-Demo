<script setup lang="ts">
// R-08: suggested-fix parameters as a form (mapping table, unit factors, date order); raw JSON under "進階"
import { ref, watch } from 'vue'

const props = defineProps<{ method: string; modelValue: Record<string, any> }>()
const emit = defineEmits<{ 'update:modelValue': [Record<string, any>] }>()

const p = ref<Record<string, any>>(structuredClone(props.modelValue ?? {}))
const json = ref(JSON.stringify(p.value, null, 2))
const jsonErr = ref<string | null>(null)
watch(() => props.modelValue, v => { p.value = structuredClone(v ?? {}); json.value = JSON.stringify(p.value, null, 2) })
function push() { json.value = JSON.stringify(p.value, null, 2); emit('update:modelValue', structuredClone(p.value)) }
function fromJson() {
  try { p.value = JSON.parse(json.value); jsonErr.value = null; emit('update:modelValue', structuredClone(p.value)) } catch (e) { jsonErr.value = `JSON 格式錯誤：${(e as Error).message}` }
}

// mapping: original → canonical
const mapRows = ref<{ from: string; to: string }[]>([])
const unitRows = ref<{ unit: string; factor: number }[]>([])
watch(p, v => {
  mapRows.value = Object.entries(v.mapping ?? {}).map(([from, to]) => ({ from, to: String(to) }))
  unitRows.value = Object.entries(v.units ?? {}).map(([unit, factor]) => ({ unit, factor: Number(factor) }))
}, { immediate: true })
function saveMap() { p.value.mapping = Object.fromEntries(mapRows.value.filter(r => r.from).map(r => [r.from, r.to])); push() }
function saveUnits() { p.value.units = Object.fromEntries(unitRows.value.filter(r => r.unit).map(r => [r.unit, Number(r.factor) || 0])); push() }
function set(k: string, v: unknown) { p.value[k] = v; push() }
</script>

<template>
  <div class="space-y-2 text-xs">
    <template v-if="method === 'standardize_categories'">
      <p class="text-muted">對照表：左邊的寫法會改成右邊（欄位 <span class="font-mono">{{ p.column }}</span>）</p>
      <table class="w-full max-w-lg"><thead class="text-left text-muted"><tr><th class="pb-1 font-normal">原始寫法</th><th /><th class="font-normal">合併成</th><th /></tr></thead>
        <tbody><tr v-for="(r, i) in mapRows" :key="i">
          <td class="py-0.5 pr-2"><input v-model="r.from" class="field w-full !py-0.5" aria-label="原始寫法" @change="saveMap" /></td><td class="px-1 text-muted">→</td>
          <td class="py-0.5 pr-2"><input v-model="r.to" class="field w-full !py-0.5" aria-label="合併成" @change="saveMap" /></td>
          <td><button type="button" class="text-muted hover:text-danger" aria-label="刪除這一列" @click="mapRows.splice(i, 1); saveMap()">✕</button></td></tr></tbody></table>
      <button type="button" class="text-data hover:underline" @click="mapRows.push({ from: '', to: '' })">＋ 加一列</button>
    </template>

    <template v-else-if="method === 'extract_number'">
      <p class="text-muted">抽出數字後乘上倍數，換成同一單位（欄位 <span class="font-mono">{{ p.column }}</span>）</p>
      <table class="max-w-sm"><thead class="text-left text-muted"><tr><th class="pb-1 pr-4 font-normal">單位</th><th class="font-normal">換算倍數</th></tr></thead>
        <tbody><tr v-for="(r, i) in unitRows" :key="i"><td class="py-0.5 pr-4 font-mono">{{ r.unit }}</td>
          <td><input v-model.number="r.factor" type="number" step="any" class="field w-28 !py-0.5" :aria-label="`${r.unit} 的換算倍數`" @change="saveUnits" /></td></tr></tbody></table>
    </template>

    <template v-else-if="method === 'convert_type'">
      <p class="text-muted">把 <span class="font-mono">{{ p.column }}</span> 轉成 {{ ({ datetime: '日期', boolean: '是／否', numeric: '數字', categorical: '類別', string: '文字' } as Record<string, string>)[p.target] ?? p.target }}</p>
      <fieldset v-if="p.target === 'datetime'" class="flex flex-wrap items-center gap-3">
        <legend class="sr-only">日期順序</legend>
        <span class="text-muted">像 05-03-2024 這種日期是：</span>
        <label><input type="radio" :checked="!p.dayfirst" @change="set('dayfirst', false)" /> 月在前（5 月 3 日）</label>
        <label><input type="radio" :checked="!!p.dayfirst" @change="set('dayfirst', true)" /> 日在前（3 月 5 日）</label>
        <label class="flex items-center gap-1">固定格式（選填）<input :value="p.format ?? ''" class="field w-32 !py-0.5 font-mono" placeholder="%d/%m/%Y" @change="set('format', ($event.target as HTMLInputElement).value || null)" /></label>
      </fieldset>
    </template>

    <template v-else-if="method === 'drop_duplicates'">
      <p class="text-muted">{{ p.subset?.length ? `依 ${p.subset.join('、')} 判斷重複` : '整列完全相同才算重複' }}</p>
      <label class="flex items-center gap-2">保留
        <select :value="p.keep ?? 'first'" class="field !py-0.5" @change="set('keep', ($event.target as HTMLSelectElement).value)">
          <option value="first">第一筆</option><option value="last">最後一筆</option></select></label>
    </template>

    <p v-else-if="method === 'drop_columns'" class="text-muted">會移除欄位：<span class="font-mono">{{ (p.columns ?? []).join('、') }}</span></p>

    <details class="mt-1" :open="!['standardize_categories', 'extract_number', 'convert_type', 'drop_duplicates', 'drop_columns'].includes(method)">
      <summary class="cursor-pointer text-muted">進階：編輯 JSON</summary>
      <textarea v-model="json" rows="5" class="field mt-1 w-full font-mono" aria-label="修正參數 JSON" @change="fromJson" />
      <p v-if="jsonErr" class="text-danger">{{ jsonErr }}</p>
    </details>
  </div>
</template>
