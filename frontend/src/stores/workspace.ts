import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import { api } from '@/services/api'
import type { Dataset, DatasetVersion } from '@/types'

const KEY = 'add.selection'

function readSaved(): { datasetId?: string; versionId?: string } {
  try { return JSON.parse(localStorage.getItem(KEY) ?? '{}') } catch { return {} }
}

/** Shared Dataset / Version context used by every page (SRS §7.1). */
export const useWorkspace = defineStore('workspace', () => {
  const datasets = ref<Dataset[]>([])
  const versions = ref<DatasetVersion[]>([])
  const datasetId = ref<string | null>(readSaved().datasetId ?? null)
  const versionId = ref<string | null>(readSaved().versionId ?? null)
  const loading = ref(false)
  const error = ref<string | null>(null)

  const dataset = computed(() => datasets.value.find(d => d.id === datasetId.value) ?? null)
  const version = computed(() => versions.value.find(v => v.id === versionId.value) ?? null)
  const columns = computed(() => version.value?.schema.map(c => c.name) ?? [])

  watch([datasetId, versionId], ([d, v]) => {
    try { localStorage.setItem(KEY, JSON.stringify({ datasetId: d, versionId: v })) } catch { /* storage unavailable */ }
  })

  async function loadDatasets() {
    loading.value = true
    error.value = null
    try {
      datasets.value = await api.get<Dataset[]>('/datasets')
      if (!datasets.value.find(d => d.id === datasetId.value)) datasetId.value = datasets.value[0]?.id ?? null
      await loadVersions()
    } catch (e) {
      error.value = (e as Error).message
    } finally {
      loading.value = false
    }
  }

  async function loadVersions(preferActive = false) {
    if (!datasetId.value) { versions.value = []; versionId.value = null; return }
    versions.value = await api.get<DatasetVersion[]>(`/datasets/${datasetId.value}/versions`)
    const active = datasets.value.find(d => d.id === datasetId.value)?.active_version_id
    if (preferActive || !versions.value.find(v => v.id === versionId.value)) versionId.value = active ?? versions.value.at(-1)?.id ?? null
  }

  async function selectDataset(id: string) {
    datasetId.value = id
    versionId.value = null
    await loadVersions(true)
  }

  async function activateVersion(id: string) {
    if (!datasetId.value) return
    await api.post(`/datasets/${datasetId.value}/active-version`, { version_id: id })
    versionId.value = id
    await loadDatasets()
  }

  /** After a cleaning apply: refresh and jump to the new active version. */
  async function refreshAfterChange() {
    datasets.value = await api.get<Dataset[]>('/datasets')
    await loadVersions(true)
  }

  return { datasets, versions, datasetId, versionId, dataset, version, columns, loading, error, loadDatasets, loadVersions, selectDataset, activateVersion, refreshAfterChange }
})
