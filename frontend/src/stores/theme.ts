// Light / dark theme. Saved per browser; first visit follows the OS setting.
import { defineStore } from 'pinia'
import { ref } from 'vue'

export type Theme = 'dark' | 'light'
const KEY = 'add.theme'

export function initialTheme(): Theme {
  try {
    const saved = localStorage.getItem(KEY)
    if (saved === 'dark' || saved === 'light') return saved
  } catch { /* storage unavailable */ }
  return window.matchMedia?.('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
}

export function applyTheme(t: Theme) {
  document.documentElement.dataset.theme = t
}

export const useTheme = defineStore('theme', () => {
  const theme = ref<Theme>(initialTheme())
  applyTheme(theme.value)
  function set(t: Theme) {
    theme.value = t
    applyTheme(t)
    try { localStorage.setItem(KEY, t) } catch { /* ignore */ }
  }
  const toggle = () => set(theme.value === 'dark' ? 'light' : 'dark')
  return { theme, set, toggle }
})

/** Read a CSS custom property from the current theme (charts, editors). */
export function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim()
}
