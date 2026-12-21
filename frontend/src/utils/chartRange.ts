// Spec §95 R-12: a few extreme values (e.g. a 9,999,999 code) squash a whole chart. Show the 1st–99th percentile range by
// default, with "show all" and "log scale" options, and say how many points are outside the view.
import type { PlotSpec } from '@/types'

export type RangeMode = 'p99' | 'all' | 'log'

function nums(spec: PlotSpec, axis: 'x' | 'y'): number[] {
  const out: number[] = []
  for (const t of (spec.data ?? []) as Record<string, unknown>[]) {
    const arr = t[axis]
    if (Array.isArray(arr)) for (const v of arr) if (typeof v === 'number' && Number.isFinite(v)) out.push(v)
  }
  return out
}

function quantile(sorted: number[], q: number): number {
  const i = (sorted.length - 1) * q
  const lo = Math.floor(i), hi = Math.ceil(i)
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (i - lo)
}

interface AxisStat { p1: number; p99: number; min: number; max: number; outside: number; positive: boolean }

function stat(values: number[]): AxisStat | null {
  if (values.length < 20) return null
  const s = [...values].sort((a, b) => a - b)
  const p1 = quantile(s, 0.01), p99 = quantile(s, 0.99), span = p99 - p1 || Math.abs(p99) || 1
  const min = s[0], max = s[s.length - 1]
  if (max - p99 <= 3 * span && p1 - min <= 3 * span) return null // no extreme values on this axis
  return { p1, p99, min, max, outside: s.filter(v => v < p1 || v > p99).length, positive: min > 0 }
}

export function hasOutliers(spec: PlotSpec): boolean {
  return !!(stat(nums(spec, 'x')) || stat(nums(spec, 'y')))
}

export function withRange(spec: PlotSpec, mode: RangeMode): PlotSpec {
  if (mode === 'all') return spec
  const layout: Record<string, any> = { ...(spec.layout ?? {}) }
  const notes: string[] = []
  for (const axis of ['x', 'y'] as const) {
    const st = stat(nums(spec, axis))
    if (!st) continue
    const key = `${axis}axis`
    if (mode === 'log' && st.positive) {
      layout[key] = { ...(layout[key] ?? {}), type: 'log' }
    } else {
      const pad = (st.p99 - st.p1) * 0.05 || 1
      layout[key] = { ...(layout[key] ?? {}), range: [st.p1 - pad, st.p99 + pad], autorange: false }
      notes.push(`${axis === 'x' ? '橫軸' : '縱軸'} ${st.outside} 個值在 1–99 百分位外（最大 ${st.max.toLocaleString()}）`)
    }
  }
  if (notes.length) {
    layout.annotations = [...(layout.annotations ?? []), { text: notes.join('；'), xref: 'paper', yref: 'paper', x: 1, y: 1.07, xanchor: 'right',
      showarrow: false, font: { size: 10 } }]
  }
  return { ...spec, layout }
}

/** Numbers in metric tables: thousands separators, scientific notation for huge values (R-12). */
export function fmtMetric(v: number | null | undefined): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return ''
  const a = Math.abs(v)
  if (a >= 1e9) return v.toExponential(3)
  if (a >= 1000) return v.toLocaleString(undefined, { maximumFractionDigits: 1 })
  return v.toFixed(4)
}
