<script setup lang="ts">
import type { ParamSchema } from '@/types'

defineProps<{ params: ParamSchema[] }>()
const model = defineModel<Record<string, any>>({ required: true })
const show = (v: unknown) => v === null ? 'None' : String(v)
</script>

<template>
  <div class="grid grid-cols-2 gap-3">
    <div v-for="p in params" :key="p.name" :class="p.type === 'bool' ? 'col-span-2' : ''">
      <label v-if="p.type !== 'bool'" class="label" :for="`hp-${p.name}`" :title="p.help">
        <span class="font-mono">{{ p.name }}</span>
        <span v-if="p.min !== undefined && (p.max ?? 0) < 1e6" class="ml-1.5 text-muted/70">{{ p.min }}–{{ p.max }}</span>
      </label>
      <select v-if="p.type === 'choice'" :id="`hp-${p.name}`" v-model="model[p.name]" class="field w-full">
        <option v-for="c in p.choices" :key="show(c)" :value="c">{{ show(c) }}</option>
      </select>
      <label v-else-if="p.type === 'bool'" class="flex items-center gap-2 text-sm"><input v-model="model[p.name]" type="checkbox" /> <span class="font-mono">{{ p.name }}</span> <span class="text-xs text-muted">{{ p.help }}</span></label>
      <input v-else :id="`hp-${p.name}`" v-model.number="model[p.name]" type="number" class="field w-full"
             :step="p.type === 'int' ? 1 : 'any'" :min="p.min" :max="p.max" :placeholder="p.nullable ? '不限' : show(p.default)" />
    </div>
    <p v-if="!params.length" class="col-span-2 text-sm text-muted">此模型沒有可調整的超參數。</p>
  </div>
</template>
