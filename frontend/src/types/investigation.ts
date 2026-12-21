// Phase 1 — investigation domain (cases, evidence, risks, reports). Mirrors backend/app/investigation.

export type StepStatus = 'not_started' | 'ready' | 'in_progress' | 'needs_attention' | 'completed' | 'skipped'
export type Severity = 'info' | 'warning' | 'error' | 'blocked'
export type Stance = 'supports' | 'contradicts' | 'contextual' | 'inconclusive'
export type HypothesisStatus = 'untested' | 'supported' | 'refuted' | 'inconclusive'

export interface Hypothesis { id: string; text: string; status: HypothesisStatus; evidence_ids: string[]; note: string }

export interface CaseStep {
  id: string; key: string; title: string; status: StepStatus; auto_status: StepStatus; manual: boolean; note: string
  optional: boolean; route: string; action: string; why: string; done_when: string
}

export interface NextAction { step_key: string; title: string; action: string; why: string; route: string; status: StepStatus }

export interface CaseProgress {
  steps_done: number; steps_total: number; open_errors: number; open_warnings: number
  untested_hypotheses: number; evidence: number; report_ready: boolean; note: string
}

export interface CaseSummary {
  id: string; title: string; objective: string; case_type: string; dataset_id: string | null; active_version_id: string | null
  target_column: string | null; focus_columns: string[]; success_criteria: string; hypotheses: Hypothesis[]
  conclusion: string; limitations: string[]; status: string; template_id: string | null; settings: Record<string, any>
  last_scan_at: string | null; created_at: string; updated_at: string
  dataset_name?: string | null; evidence_count?: number; open_risks?: Partial<Record<Severity, number>>; progress?: CaseProgress
}

export interface CaseDetail extends CaseSummary {
  dataset?: { id: string; name: string; active_version_id: string | null } | null
  version?: { id: string; version_number: number; label: string; row_count: number; column_count: number; columns: string[] } | null
  version_drift?: boolean
  steps: CaseStep[]; next_action: NextAction | null; summary: CaseProgress
}

export interface CaseTemplate {
  id: string; title: string; case_type: string; objective: string; target: string | null; focus_columns: string[]
  success_criteria: string; hypotheses: string[]; learning_goals: string[]; traps: string[]; available: boolean
}

export interface Evidence {
  id: string; case_id: string; title: string; claim: string; stance: Stance; source_type: string; source_id: string
  dataset_version_id: string | null; version_number: number | null; version_status: 'current' | 'older_version' | 'missing' | null
  stale: boolean
  source_status: 'available' | 'deleted'; snapshot: Record<string, any> & { kind: string; link?: { route: string; query: Record<string, string> } }
  interpretation: string; limitations: string[]; hypothesis_id: string | null; position: number; created_at: string
}

export interface RiskFinding {
  id: string; case_id: string; check_code: string; dimension: string; dimension_label: string; severity: Severity; title: string
  scope: Record<string, any>; evidence: Record<string, any>; why: string; recommendation: string
  auto_fix: { method: string; params: Record<string, any>; note?: string } | null; auto_fixable: boolean; revalidate: string
  status: 'open' | 'resolved' | 'dismissed'; resolved_by: string | null; resolution: Record<string, any> | null
  first_seen_at: string; last_seen_at: string
}

export interface RiskList {
  case_id: string; last_scan_at: string | null; note: string; items: RiskFinding[]
  summary: { open: Record<Severity, number>; by_dimension: Record<string, { label: string; open: number }> }
  scan?: { new: number; reopened: number; resolved: number }
}

export interface ReportSection {
  key: string; title: string; visible: boolean; position: number; text: string
  evidence_ids: string[] | null; dashboard_ids: string[]
}
export interface Report {
  id: string; case_id: string | null; title: string; sections: ReportSection[]; status: 'draft' | 'rendered' | 'published' | 'locked'; revision: number
  artifact: { key: string; size: number; checksum: string } | null; rendered_at: string | null; updated_at: string; required_sections: string[]
  template_id: string; published_revision: number | null; locked_at: string | null; locked_by: string | null
}

export const STEP_LABEL: Record<StepStatus, string> = {
  not_started: '尚未開始', ready: '可以開始', in_progress: '進行中', needs_attention: '需要處理', completed: '完成', skipped: '略過',
}
export const SEVERITY_LABEL: Record<Severity, string> = { blocked: '阻擋', error: '錯誤', warning: '警告', info: '提示' }
export const SEVERITY_ICON: Record<Severity, string> = { blocked: '⛔', error: '✕', warning: '⚠', info: 'ℹ' }
export const STANCE_LABEL: Record<Stance, string> = { supports: '支持', contradicts: '反駁', contextual: '背景', inconclusive: '無定論' }
export const HYP_LABEL: Record<HypothesisStatus, string> = { untested: '未檢驗', supported: '獲得支持', refuted: '被反駁', inconclusive: '無定論' }
export const CASE_TYPES: { id: string; label: string }[] = [
  { id: 'explore', label: '探索' }, { id: 'clean', label: '資料清理' }, { id: 'hypothesis', label: '統計驗證' },
  { id: 'predict', label: '預測' }, { id: 'cluster', label: '分群' }, { id: 'anomaly', label: '異常偵測' }, { id: 'custom', label: '自訂' },
]
