// The assistant's specialists (backend: agents/state.py AGENTS) and tool labels shown in the chat.
export type AgentCode = 'guide' | 'analyst' | 'stats' | 'sql' | 'python' | 'ml'

export const AGENTS: Record<AgentCode, { name: string; icon: string; role: string }> = {
  guide: { name: '導覽員', icon: '🧭', role: '平台功能與方法知識' },
  analyst: { name: '分析師', icon: '📊', role: '多步驟資料工作' },
  stats: { name: '統計顧問', icon: '📐', role: '選方法、檢查假設、執行與解讀檢定' },
  sql: { name: 'SQL 工程師', icon: '🗄', role: '查答案、寫 SQL、修 SQL' },
  python: { name: 'Python 工程師', icon: '🐍', role: '寫、跑、修 Python' },
  ml: { name: 'ML 教練', icon: '🎓', role: '教學、診斷、優化、特徵建議' },
}

export const TOOL_LABEL: Record<string, string> = {
  inspect_dataset: '檢查資料', run_eda: 'Auto EDA', run_statistical_test: '統計檢定', execute_sql: '執行 SQL', query_data: '產生並執行 SQL',
  preview_cleaning: '預覽清理', apply_cleaning: '套用清理', list_models: '列出模型', train_model: '訓練模型', clone_experiment: '沿用設定重新訓練',
  compare_experiments: '比較實驗', suggest_features: '建議特徵', preview_features: '預覽特徵', create_feature_set: '建立特徵集',
  list_experiments: '列出實驗', search_docs: '查平台文件', get_doc: '讀文件', list_capabilities: '列出功能', page_link: '頁面連結',
  choose_test: '選擇統計方法', check_assumptions: '檢查假設', get_schema: '讀取欄位', column_values: '查欄位值', validate_sql: '檢查 SQL',
  explain_sql: 'EXPLAIN', lint_python: '檢查程式', run_python: '執行 Python', save_python_version: '存成新版本', get_experiment: '讀取實驗',
  diagnose_experiment: '診斷模型', propose_automl_plan: '產生 AutoML 計畫',
}

export interface AskContext {
  agent?: AgentCode
  sql?: string
  code?: string
  error?: string
  experiment_id?: string
  analysis_id?: string
  action?: { tool: string; args: Record<string, unknown>; title?: string }
}
