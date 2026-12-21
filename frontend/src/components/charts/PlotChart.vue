<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { PlotSpec } from '@/types'
import { cssVar, useTheme } from '@/stores/theme'

const props = defineProps<{ spec: PlotSpec; height?: number; caption?: string }>()
const el = ref<HTMLDivElement | null>(null)
let Plotly: typeof import('plotly.js-dist-min') | null = null
let ro: ResizeObserver | null = null

// Saved figures carry color *tokens* (backend/app/core/palette.py); they are swapped for the active theme here,
// so the same chart reads correctly in the dark and the light theme.
const TOKENS: Record<string, string> = {
  '#a395e8': '--chart-1', '#e2a3c7': '--chart-2', '#7fbfbf': '--chart-3', '#e3c08a': '--chart-4',
  '#8fa9e6': '--chart-5', '#9fcfa3': '--chart-6', '#e48f8f': '--color-danger', '#c8c0d8': '--chart-other',
  '#24212e': '--color-panel', '#2e2a3a': '--color-raised', '#ef8a8a': '--color-danger',
}

function remap(x: any, table: Record<string, string>): any {
  if (typeof x === 'string') return table[x.toLowerCase()] ?? x
  if (Array.isArray(x)) return x.map(v => remap(v, table))
  if (x && typeof x === 'object') return Object.fromEntries(Object.entries(x).map(([k, v]) => [k, remap(v, table)]))
  return x
}

function themed(raw: Record<string, any>) {
  // Figures built in Python carry Plotly's default template; drop it so the app theme applies.
  const { template: _template, ...rest } = raw
  const table = Object.fromEntries(Object.entries(TOKENS).map(([k, v]) => [k, cssVar(v)]))
  const layout = remap(rest, table)
  const axis = (a: Record<string, any> = {}) => ({ gridcolor: cssVar('--chart-grid'), zerolinecolor: cssVar('--chart-zero'), linecolor: cssVar('--color-line'), ...a })
  const ax: Record<string, any> = {}
  for (const k of Object.keys(layout)) if (/^[xy]axis\d*$/.test(k)) ax[k] = axis(layout[k])
  return {
    ...layout,
    ...ax,
    title: layout.title ? { ...layout.title, font: { size: 13, color: cssVar('--chart-title') }, x: 0, xanchor: 'left' } : undefined,
    paper_bgcolor: 'rgba(0,0,0,0)',
    plot_bgcolor: 'rgba(0,0,0,0)',
    font: { family: 'IBM Plex Sans, Noto Sans TC, sans-serif', color: cssVar('--chart-text'), size: 11 },
    colorway: ['--chart-1', '--chart-2', '--chart-3', '--chart-4', '--chart-5', '--chart-6'].map(cssVar),
    hoverlabel: { bgcolor: cssVar('--color-raised'), bordercolor: cssVar('--color-line'), font: { color: cssVar('--color-fg') } },
    margin: { t: 36, r: 12, b: 44, l: 52, ...(layout.margin ?? {}) },
    xaxis: axis(layout.xaxis),
    yaxis: axis(layout.yaxis),
    legend: { orientation: 'h', x: 1, xanchor: 'right', y: 1.02, yanchor: 'bottom', bgcolor: 'rgba(0,0,0,0)', ...(layout.legend ?? {}) },
    autosize: true,
    height: props.height ?? 320,
  }
}

async function render() {
  if (!el.value) return
  Plotly ??= (await import('plotly.js-dist-min')).default as any
  if (!el.value) return // unmounted while Plotly was loading
  const table = Object.fromEntries(Object.entries(TOKENS).map(([k, v]) => [k, cssVar(v)]))
  await Plotly!.react(el.value, remap(props.spec.data, table) as any, themed(props.spec.layout) as any, { displaylogo: false, responsive: true, modeBarButtonsToRemove: ['lasso2d', 'select2d'] })
}

onMounted(() => {
  render()
  ro = new ResizeObserver(() => { if (el.value && Plotly) Plotly.Plots.resize(el.value) })
  if (el.value) ro.observe(el.value)
})
watch(() => props.spec, render, { deep: false })
const theme = useTheme()
watch(() => theme.theme, () => requestAnimationFrame(render))
onBeforeUnmount(() => { ro?.disconnect(); if (el.value && Plotly) Plotly.purge(el.value) })
</script>

<template>
  <figure class="min-w-0">
    <div ref="el" role="img" :aria-label="(spec.layout as any)?.title?.text ?? 'chart'" />
    <figcaption v-if="caption" class="px-1 pt-1 text-xs text-muted">{{ caption }}</figcaption>
  </figure>
</template>
