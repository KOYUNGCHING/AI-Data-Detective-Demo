<script setup lang="ts">
const props = defineProps<{
  columns: { name: string; dtype?: string }[]
  rows: Record<string, unknown>[] | unknown[][]
  sortBy?: string | null
  sortDesc?: boolean
  sortable?: boolean
  maxHeight?: string
  highlight?: string[]
}>()
const emit = defineEmits<{ sort: [column: string] }>()

function cell(row: Record<string, unknown> | unknown[], i: number, name: string): unknown {
  return Array.isArray(row) ? row[i] : (row as Record<string, unknown>)[name]
}
function fmt(v: unknown): string {
  if (v === null || v === undefined) return ''
  if (typeof v === 'number') return Number.isInteger(v) ? String(v) : v.toPrecision(6).replace(/\.?0+$/, '')
  if (typeof v === 'boolean') return v ? 'true' : 'false'
  return String(v)
}
function isNum(v: unknown) { return typeof v === 'number' }
</script>

<template>
  <div class="overflow-auto rounded border border-line" :style="{ maxHeight: props.maxHeight ?? '520px' }">
    <table class="w-full border-collapse text-[13px]">
      <thead class="sticky top-0 z-10 bg-raised">
        <tr>
          <th v-for="c in columns" :key="c.name" scope="col"
              class="whitespace-nowrap border-b border-line px-3 py-2 text-left font-medium"
              :class="highlight?.includes(c.name) ? 'text-evidence' : ''"
              :aria-sort="sortBy === c.name ? (sortDesc ? 'descending' : 'ascending') : undefined">
            <button v-if="sortable" class="flex items-center gap-1 hover:text-evidence" @click="emit('sort', c.name)">
              {{ c.name }}<span v-if="sortBy === c.name" aria-hidden="true">{{ sortDesc ? '▾' : '▴' }}</span>
            </button>
            <span v-else>{{ c.name }}</span>
            <span v-if="c.dtype" class="block text-[11px] font-normal text-muted">{{ c.dtype }}</span>
          </th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(r, ri) in rows" :key="ri" class="odd:bg-ink/40 hover:bg-raised/60">
          <td v-for="(c, ci) in columns" :key="c.name"
              class="max-w-[22rem] truncate border-b border-line/50 px-3 py-1.5 font-mono text-[12.5px]"
              :class="[isNum(cell(r, ci, c.name)) ? 'text-right tabular-nums' : '', highlight?.includes(c.name) ? 'bg-evidence-soft' : '']"
              :title="fmt(cell(r, ci, c.name))">
            <span v-if="cell(r, ci, c.name) === null || cell(r, ci, c.name) === undefined" class="text-muted/60 italic">null</span>
            <template v-else>{{ fmt(cell(r, ci, c.name)) }}</template>
          </td>
        </tr>
        <tr v-if="!rows.length"><td :colspan="columns.length || 1" class="px-3 py-6 text-center text-muted">沒有符合條件的資料列</td></tr>
      </tbody>
    </table>
  </div>
</template>
