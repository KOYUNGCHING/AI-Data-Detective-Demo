// Guided layer content (spec §23): page purpose, when to use it, common mistakes, and plain-language terms.
// Professional mode shows the same text behind a "?" button; nothing here changes what the tools compute.

export interface PageHelp {
  guidedLabel: string // nav label in Guided mode; the professional name stays as the subtitle
  purpose: string
  when: string
  pitfalls: string[]
  terms?: string[]
}

export const PAGE_HELP: Record<string, PageHelp> = {
  overview: { guidedLabel: '首頁', purpose: '看目前的案件、未處理的風險、最近的證據與報告，以及目前資料集的概況。', when: '每次回來繼續工作時。', pitfalls: ['案件完成度只代表流程進度，不代表結論正確。'] },
  tutorial: { guidedLabel: '教學關卡', purpose: '像遊戲一樣一關一關操作真正的平台，每一步都會標出要點哪裡、會出現什麼。', when: '第一次使用，或想複習某個流程時。', pitfalls: ['關卡會真的建立資料版本與證據；那是你的練習案件，可以在案件頁重設。'] },
  dashboard: { guidedLabel: 'Dashboard（拖拉排版）', purpose: '把證據、圖表、KPI、SQL 表格與風險摘要排成一頁，可以發布版本、匯出成 HTML 或列印。', when: '要把結果給別人看時。', pitfalls: ['「快照」元件是建立當時的結果；標示「舊」代表資料已經有新版本。', '篩選只會套用在「即時」元件（KPI、SQL 表格）。'] },
  workflows: { guidedLabel: '流程（一鍵重跑）', purpose: '把一份資料的清理與分析步驟記成流程，換一份新資料就能一次重跑。', when: '每月新資料、同樣的分析要重做時。', pitfalls: ['新資料欄位名稱不同時，要先對應，否則不會執行。', '欄位型態改變時，清理與統計結果可能不同。'] },
  settings: { guidedLabel: '成員與紀錄', purpose: '管理工作區成員、角色與邀請，查看誰做了什麼。', when: '要和別人一起分析時。', pitfalls: ['viewer 只能看；reviewer 可以留言；analyst 以上才能修改資料與分析。'] },
  cases: { guidedLabel: '我的案件', purpose: '用一個「調查問題」把資料、分析、證據與報告串起來。', when: '開始一份新的分析，或想照步驟完成一個範例時。', pitfalls: ['問題寫得太廣（例如「分析這份資料」）會很難判斷何時算完成。'], terms: ['hypothesis'] },
  case: { guidedLabel: '案件首頁', purpose: '看這個案件走到哪一步、下一步做什麼，並寫下假設與結論。', when: '隨時。', pitfalls: ['跳過「處理品質問題」直接建模，常常得到漂亮但錯的結果。'], terms: ['hypothesis', 'version'] },
  data: { guidedLabel: '上傳資料（Datasets）', purpose: '上傳 CSV／Excel／Parquet，原始檔永遠不會被改寫。', when: '第一步。', pitfalls: ['欄位名稱或編碼不對時，先在上傳選項指定編碼與分隔符號。'], terms: ['version'] },
  profile: { guidedLabel: '了解資料（Profiling）', purpose: '每個欄位的型態、缺值、分布，以及自動找出的品質問題。', when: '上傳之後、清理之前。', pitfalls: ['「看起來像數字」的欄位可能夾雜單位或缺值記號。', '識別碼（ID）不應該拿來做統計或當特徵。'], terms: ['missing', 'outlier'] },
  cleaning: { guidedLabel: '清理資料（Cleaning Studio）', purpose: '先預覽、再確認；每次套用都產生新版本，可以隨時切回舊版本。', when: 'Profiling 找到問題時。', pitfalls: ['刪掉離群值前先確認它是錯誤還是真實的少數情況。', '轉換型別後被變成缺值的比例很高，通常代表選錯型別。'], terms: ['version', 'missing', 'outlier'] },
  eda: { guidedLabel: '探索關係（Auto EDA）', purpose: '自動產生分布、相關與雙變量圖，用來找值得驗證的模式。', when: '資料清理後、提出假設前。', pitfalls: ['EDA 只是探索：圖上的差異要再用統計檢定確認。', '相關不代表因果。'], terms: ['correlation'] },
  statistics: { guidedLabel: '驗證假設（Statistics）', purpose: '用統計檢定判斷差異或關聯是否可能只是隨機波動，並看效果量與假設檢查。', when: '有具體假設時（例如「A 組平均比 B 組高」）。', pitfalls: ['只看 p 值：大樣本時微小差異也會顯著，要看效果量。', '同一份資料做很多次檢定，總會碰巧有幾個顯著。', '假設不成立時，參考結果中的穩健替代方法。'], terms: ['p_value', 'effect_size', 'ci', 'assumption', 'multiple_testing'] },
  sql: { guidedLabel: '查詢資料（SQL）', purpose: '用唯讀 SQL 彙整、分組與篩選。表格名稱顯示在左側；也可以用 data。', when: '需要精確的分組數字或自訂彙整時。', pitfalls: ['彙整結果不含統計檢定；差異是否可靠要再檢定。'] },
  python: { guidedLabel: '自訂分析（Python）', purpose: '在隔離沙箱中執行 pandas／sklearn 程式；要存成新版本時需要明確確認。', when: '內建工具做不到的分析。', pitfalls: ['沙箱沒有網路，也不能讀寫專案檔案。'] },
  features: { guidedLabel: '建立特徵（Features）', purpose: '用定義（而不是直接改資料）建立特徵，訓練時在每個 fold 內重新擬合，避免洩漏。', when: '建模前。', pitfalls: ['用目標欄位計算出的特徵會讓模型「偷看答案」。'], terms: ['feature', 'leakage', 'one_hot'] },
  ml: { guidedLabel: '建立模型（ML）', purpose: '設定目標、特徵、切分與模型；在驗證集比較，最後只評估一次測試集。', when: '預測型問題，資料清理完成後。', pitfalls: ['分類不平衡時 accuracy 會騙人。', '看過測試集分數後再調參，測試集就失效了。', '分數「好得不合理」通常是資料洩漏。'], terms: ['target', 'baseline', 'cross_validation', 'test_set', 'overfitting', 'leakage', 'imbalance', 'rmse', 'r2', 'f1'] },
  evidence: { guidedLabel: '證據板', purpose: '把支持或反駁某個主張的結果收集起來，每項都連回原始結果與資料版本。', when: '在任何頁面看到重要結果時按「＋ 證據」。', pitfalls: ['證據要寫清楚它支持什麼主張，以及至少一項限制。'], terms: ['evidence', 'correlation'] },
  risks: { guidedLabel: '風險中心', purpose: '集中顯示資料品質、統計、洩漏、模型驗證、用語與重現性的問題，並說明為什麼重要與怎麼修。', when: '清理後、建模後、寫報告前各掃描一次。', pitfalls: ['沒有發現問題不代表結論一定正確。', '忽略一個問題要寫下理由，它會出現在報告的限制中。'], terms: ['leakage', 'multiple_testing'] },
  reports: { guidedLabel: '調查報告', purpose: '把問題、資料、證據、風險與重現資訊整理成一份可列印的 HTML 報告。', when: '案件接近完成時。', pitfalls: ['「風險與限制」與「重現資訊」兩節不能隱藏。'] },
}

export const GLOSSARY: Record<string, { term: string; plain: string; caution?: string }> = {
  p_value: { term: 'p 值', plain: '如果其實沒有差異，看到這麼大（或更大）差異的機率。越小代表越不像只是巧合。', caution: '不是「結論正確的機率」，也不代表差異大小。' },
  effect_size: { term: '效果量', plain: '差異或關聯有多大（例如 Cohen\'s d、η²），和樣本數無關。', caution: '顯著但效果量很小，實務上可能不重要。' },
  ci: { term: '信賴區間（CI）', plain: '估計值可能落在的範圍；越窄代表越精確。' },
  assumption: { term: '檢定假設', plain: '方法成立的前提，例如常態、變異數相近、觀測彼此獨立。', caution: '不成立時改看穩健方法（Welch、Kruskal-Wallis）。' },
  multiple_testing: { term: '多重比較', plain: '做越多次檢定，越可能有幾個碰巧顯著。', caution: '需要 Holm／Benjamini-Hochberg 等校正。' },
  correlation: { term: '相關', plain: '兩個變數一起變大或變小的程度（-1 到 1）。', caution: '相關不代表因果。' },
  missing: { term: '缺值', plain: '沒有資料的格子；可能是空白，也可能是 N/A、- 之類的記號。' },
  outlier: { term: '離群值', plain: '和大多數值差很多的值；可能是錯誤，也可能是真實的極端情況。' },
  version: { term: '資料版本', plain: '每次清理都會產生新版本，原始資料不會被覆寫，可以隨時切回。' },
  hypothesis: { term: '假設', plain: '一個可以被資料檢驗的具體說法，例如「有電梯的物件租金比較高」。' },
  evidence: { term: '證據', plain: '一個分析結果，加上它支持或反駁的主張、你的解讀與限制。' },
  feature: { term: '特徵', plain: '模型用來預測的輸入欄位。' },
  one_hot: { term: 'One-hot 編碼', plain: '把類別欄位轉成多個 0／1 欄位，讓模型可以使用。' },
  target: { term: '目標欄位', plain: '要預測的欄位（例如租金、是否流失）。' },
  leakage: { term: '資料洩漏', plain: '特徵裡包含了預測當下不會知道的資訊（例如由答案算出來的欄位），模型會得到不真實的高分。' },
  baseline: { term: '基準', plain: '最簡單的猜法（例如永遠猜平均值或多數類別）；模型至少要比它好。' },
  cross_validation: { term: '交叉驗證', plain: '把訓練資料輪流切成多份，用來估計模型在新資料上的表現。' },
  test_set: { term: '最終測試集', plain: '一開始就保留、調參時完全不看的資料，只在最後評估一次。' },
  overfitting: { term: '過度擬合', plain: '模型記住訓練資料，訓練分數遠高於驗證分數。' },
  imbalance: { term: '類別不平衡', plain: '某一類別非常少（例如流失只有 5%）。', caution: '用 macro-F1、ROC AUC 而不是 accuracy。' },
  rmse: { term: 'RMSE', plain: '預測平均大約差多少（和目標同單位，例如「平均差 3,000 元」）。' },
  r2: { term: 'R²', plain: '模型解釋了目標變異的多少比例（0–1，越高越好）。' },
  f1: { term: 'F1', plain: '同時考慮「抓到多少」與「抓得準不準」的分類指標。' },
}
