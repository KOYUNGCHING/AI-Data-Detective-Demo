export interface ColumnSchema { name: string; dtype: string }

export interface DatasetVersion {
  id: string
  dataset_id: string
  parent_id: string | null
  version_number: number
  label: string
  schema: ColumnSchema[]
  semantic_overrides: Record<string, string>
  row_count: number
  column_count: number
  fingerprint: string
  created_at: string
  operation?: { id: string; method: string; params: Record<string, unknown>; affected_rows: number } | null
}

export interface Dataset {
  id: string
  name: string
  sql_name: string
  original_filename: string
  format: string
  size_bytes: number
  fingerprint: string
  active_version_id: string | null
  load_options: Record<string, unknown>
  created_at: string
  active_version?: DatasetVersion | null
}

export interface PlotSpec { data: Record<string, unknown>[]; layout: Record<string, unknown> }

export interface ChartArtifact {
  id: string
  title: string
  kind?: string
  source_kind: string
  source_artifact_id: string
  dataset_version_id: string | null
  created_at: string
  spec: PlotSpec
  columns?: string[]
}

export interface ColumnProfile {
  name: string
  physical_dtype: string
  semantic_type: string
  inferred_semantic_type: string
  semantic_overridden: boolean
  null_count: number
  null_rate: number
  unique_count: number
  unique_rate: number
  sample_values: unknown[]
  role: string
  numeric_stats?: Record<string, number | null>
  top_values?: { value: string; count: number; proportion: number }[]
}

export interface QualityIssue { check: string; severity: 'error' | 'warning' | 'info'; column: string | null; message: string; message_zh?: string; details: Record<string, unknown> }

export interface Profile {
  version_id: string
  row_count: number
  column_count: number
  missing_cells: number
  missing_rate: number
  duplicate_rows: number
  memory_bytes: number
  columns: ColumnProfile[]
  quality_issues: QualityIssue[]
  semantic_type_counts: Record<string, number>
}

export interface PreviewPage {
  version_id: string
  columns: ColumnSchema[]
  rows: Record<string, unknown>[]
  page: number
  page_size: number
  total_rows: number
  total_pages: number
}

export interface ParamSchema {
  name: string
  type: 'int' | 'float' | 'bool' | 'choice'
  default: unknown
  min?: number
  max?: number
  choices?: unknown[]
  nullable?: boolean
  help?: string
}

export interface ModelInfo {
  id: string
  name: string
  task_type: string
  available: boolean
  requires: string | null
  description: string
  parameters: ParamSchema[]
}

export interface Job { id: string; status: string; progress: number; logs: { t: string; msg: string }[]; error: string | null }

export interface Experiment {
  id: string
  name: string
  dataset_id: string
  dataset_version_id: string
  task_type: string
  model_id: string
  status: string
  config: Record<string, any>
  metrics: Record<string, any>
  warnings: { code: string; severity: string; message: string }[]
  chart_ids: string[]
  repro: Record<string, any>
  job_id: string | null
  created_at: string
  charts?: ChartArtifact[]
  job?: Job | null
}

/** Chinese names for data-quality check codes (mirrors backend data_engine/messages_zh.CHECK_LABEL). */
export const CHECK_LABEL: Record<string, string> = {
  duplicates: '重複列', missing: '缺值', constant: '常數欄', high_cardinality: '類別過多', duplicate_ids: 'ID 重複',
  potential_outliers: '可能的極端值', boolean_like: '是否值寫法不一', numbers_with_units: '數字夾帶單位',
  invalid_types: '型別不一致', invalid_dates: '無法解析的日期', mixed_date_formats: '日期格式混用',
  ambiguous_dates: '日／月順序不明', inconsistent_categories: '類別大小寫不一', possible_aliases: '疑似同義類別',
}
