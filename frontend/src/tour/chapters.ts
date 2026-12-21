// Interactive tutorial ("教學關卡"): game-like chapters that walk through the real app, one click at a time.
// Each step highlights an element marked with data-tour="…" and either waits for "下一步", for the user to
// click the highlighted element, or for something to appear on screen. Nothing here calls the API itself —
// the user does every action, so the tutorial teaches the real workflow.

export type Advance = 'next' | 'click' | 'appear'

export interface TourStep {
  title: string
  body: string
  target?: string // data-tour value to highlight; none = centred card
  route?: string // '/cases/current' = the tutorial case
  advance: Advance
  appear?: string // for advance === 'appear': wait for this data-tour element
  task?: string // the short "任務" line shown for click / appear steps
}

export interface Chapter {
  id: string
  title: string
  subtitle: string
  icon: string
  xp: number
  badge: string
  needsCase?: boolean // needs the 台北租屋調查案 created in chapter 2
  steps: TourStep[]
}

export const CHAPTERS: Chapter[] = [
  {
    id: 'base', title: '關卡 1　認識偵探基地', subtitle: '畫面上每個區塊是做什麼的', icon: '🧭', xp: 50, badge: '新手偵探',
    steps: [
      { title: '歡迎來到 AI Data Detective', body: '你是一名資料偵探。這個平台會幫你從**髒資料**一路查到**可以交出去的報告**。\n\n每一關都會告訴你：點哪裡、會出現什麼、那是什麼意思。按「下一步」開始。', advance: 'next', route: '/' },
      { title: '左側：工具列', body: '這裡是所有工具。上面是**資料**（了解、清理、探索、驗證），中間是**程式**與**建模**，下面是**調查**：證據板、風險中心、報告。', target: 'nav', advance: 'next' },
      { title: '案件', body: '一個**案件**就是一個調查問題。選了案件之後，你在任何頁面找到的結果都可以收進這個案件。', target: 'header-case', advance: 'next' },
      { title: '資料集與版本', body: '這兩個選單決定所有頁面在看**哪一份資料的哪一個版本**。每次清理都會產生新版本，原始資料永遠不會被改掉。', target: 'header-dataset', advance: 'next' },
      { title: '專業／引導模式', body: '**引導模式**會在每頁上方說明目的與常見錯誤；**專業模式**只留下工具。兩種模式用的是同一套分析。', target: 'mode-toggle', advance: 'next' },
      { title: 'AI 助手小精靈', body: '右下角的小精靈是 AI 助手，在任何頁面都可以問它問題，也可以拖到別的位置。它算出的數字都來自同一套工具。', target: 'agent-sprite', advance: 'next' },
      { title: '第一關完成！', body: '你已經認識基地了。下一關要接下第一個案件。', advance: 'next' },
    ],
  },
  {
    id: 'case', title: '關卡 2　接下第一個案件', subtitle: '用範例資料開一個調查', icon: '📁', xp: 100, badge: '接案成功',
    steps: [
      { title: '案件頁', body: '這裡列出範例案件和你的案件。範例會建立一份**獨立的資料副本**，怎麼玩都不會弄壞別的資料。', route: '/cases', advance: 'next' },
      { title: '開始調查', body: '「台北租屋調查案」的資料故意弄得很髒：重複的 ID、坪和 m² 混用、好幾種「是／否」寫法……', target: 'template-taipei_rentals', advance: 'click', task: '點「開始調查」' },
      { title: '案件首頁', body: '這裡是案件的總部。', advance: 'appear', appear: 'next-action', task: '等待案件首頁出現…' },
      { title: '下一步', body: '平台會根據你**實際做了什麼**，告訴你現在該做的**一件事**和原因。卡關時先看這裡。', target: 'next-action', advance: 'next' },
      { title: '調查步驟', body: '8 個步驟會自動打勾。例如「處理品質問題」要等風險中心沒有未處理的品質警告才會完成。\n\n注意：完成度只代表**流程**，不代表結論正確。', target: 'case-steps', advance: 'next' },
      { title: '假設', body: '偵探要先有**可以被檢驗的猜想**。範例已經放了三個假設，現在都是「未檢驗」。之後用統計檢定來驗證。', target: 'hypotheses', advance: 'next' },
      { title: '第二關完成！', body: '案件開好了。下一關：掃描犯罪現場，看看資料哪裡有問題。', advance: 'next' },
    ],
  },
  {
    id: 'scan', title: '關卡 3　掃描犯罪現場', subtitle: '風險中心一次找出所有問題', icon: '🔍', xp: 100, badge: '現場鑑識', needsCase: true,
    steps: [
      { title: '風險中心', body: '風險中心會檢查六個面向：資料品質、統計、資料洩漏、模型驗證、用語、可重現性。', route: '/risks', advance: 'next' },
      { title: '開始掃描', body: '按下去之後，平台會掃描案件目前的資料版本，以及做過的分析。', target: 'risk-scan', advance: 'click', task: '點「重新掃描」' },
      { title: '等待結果', body: '', advance: 'appear', appear: 'risk-item', task: '掃描中…' },
      { title: '六個面向', body: '每一格是一個面向和它**未處理**的問題數。點一格可以只看那一類。', target: 'risk-dimensions', advance: 'next' },
      { title: '讀一張風險卡', body: '每張卡都有：**嚴重度**（⛔ 阻擋、✕ 錯誤、⚠ 警告、ℹ 提示）、**為什麼重要**、**建議**、**如何確認修好了**。\n\n不想處理的問題可以「保留並說明」，理由會寫進報告的限制。', target: 'risk-item', advance: 'next' },
      { title: '第三關完成！', body: '你找到了一堆線索。下一關：動手修正其中一個，並發現一個藏起來的陷阱。', advance: 'next' },
    ],
  },
  {
    id: 'fix', title: '關卡 4　修正線索、揪出陷阱', subtitle: '單位統一後，洩漏欄位現形', icon: '🧹', xp: 150, badge: '洩漏獵人', needsCase: true,
    steps: [
      { title: '坪和 m² 混用', body: '`area` 欄位有的寫「坪」有的寫「m2」，這樣不能直接比較或計算。平台已經準備好建議的修正。', route: '/risks', target: 'fix-units', advance: 'click', task: '點這張卡上的「預覽建議修正」' },
      { title: '先預覽，再決定', body: '預覽會告訴你**影響幾列**，以及會用什麼參數（1 m² = 0.3025 坪）。這時候資料還沒有被改。', advance: 'appear', appear: 'fix-preview', task: '等待預覽出現…' },
      { title: '看清楚再確認', body: '這裡顯示影響的列數；參數可以修改。平台**不會自動改資料**，一定要你勾選確認。', target: 'fix-preview', advance: 'next' },
      { title: '勾選確認', body: '套用後會建立一個**新版本**，舊版本隨時可以切回。', target: 'fix-confirm', advance: 'click', task: '勾選「我確認要建立新的資料版本」' },
      { title: '套用修正', body: '', target: 'fix-apply', advance: 'click', task: '點「套用修正」' },
      { title: '陷阱現形', body: '單位統一以後，平台發現 `rent_per_ping`（每坪租金）其實是**用租金算出來的**——拿它來預測租金，等於偷看答案。', advance: 'appear', appear: 'risk-leak', task: '等待重新掃描…' },
      { title: '資料洩漏', body: '這種錯誤**不能被忽略**。訓練模型和特徵工程都會自動擋下它。很多「準確率 99%」的模型就是這樣來的。', target: 'risk-leak', advance: 'next' },
      { title: '第四關完成！', body: '你修好了單位，也抓到了洩漏欄位。下一關：用統計檢定驗證假設。', advance: 'next' },
    ],
  },
  {
    id: 'stats', title: '關卡 5　驗證假設', subtitle: '圖上的差異是不是巧合？', icon: '📊', xp: 150, badge: '統計審判官', needsCase: true,
    steps: [
      { title: '統計檢定', body: '假設：「不同行政區的平均租金不同」。我們要知道差異是不是只是隨機波動。', route: '/statistics', advance: 'next' },
      { title: '方法選擇器', body: '不知道該用哪個檢定？描述你的研究設計，平台會建議方法。這個假設是「比較組間差異」、結果是「數值」、組數超過 2。', target: 'stat-selector', advance: 'next' },
      { title: '請平台建議', body: '把「組數」改成 **12**（行政區數），再按「建議方法」。', target: 'stat-selector', advance: 'appear', appear: 'stat-recommendation', task: '設定組數後點「建議方法」' },
      { title: '採用建議', body: '建議是 **Welch\'s ANOVA**：它不假設各組變異數相同，比較穩健。點它就會自動選好方法。', target: 'stat-recommendation', advance: 'click', task: '點第一個建議' },
      { title: '設定變數', body: '數值欄位選 **monthly_rent**，分組欄位選 **district**，然後按「執行檢定」。', target: 'stat-form', advance: 'appear', appear: 'stat-result', task: '選好欄位後點「執行檢定」' },
      { title: '讀結果', body: '看三件事：\n- **p 值**：小於 0.05 代表差異不太可能是巧合\n- **效果量**：差異有多大，和樣本數無關\n- **假設檢查**：方法的前提有沒有成立\n\n下方還有診斷圖和限制。', target: 'stat-result', advance: 'next' },
      { title: '收進證據板', body: '重要結果要收進案件，之後才能放進報告。', target: 'stat-add-evidence', advance: 'click', task: '點「＋ 證據」' },
      { title: '寫下主張', body: '', advance: 'appear', appear: 'add-evidence-dialog', task: '等待視窗出現…' },
      { title: '寫下主張', body: '寫一句這個結果**支持什麼**，例如「不同行政區的平均租金不同」；立場選「支持」，對應第一個假設。', target: 'add-evidence-dialog', advance: 'appear', appear: 'toast', task: '填好後點「加入證據板」' },
      { title: '第五關完成！', body: '你用統計檢驗了假設，並留下證據。下一關：整理證據。', advance: 'next' },
    ],
  },
  {
    id: 'evidence', title: '關卡 6　整理證據', subtitle: '每個證據都能追回來源', icon: '🗂️', xp: 100, badge: '證據管理員', needsCase: true,
    steps: [
      { title: '證據板', body: '這裡收集案件的所有證據。每一項都記得它來自**哪個結果、哪個資料版本**。', route: '/evidence', advance: 'appear', appear: 'evidence-card', task: '載入中…' },
      { title: '一張證據卡', body: '上方標籤：**立場**（支持／反駁／背景／無定論）、**來源類型**、**資料版本**。如果之後資料被清理，這裡會標示「舊版本」。', target: 'evidence-card', advance: 'next' },
      { title: '解讀與限制', body: '按「編輯解讀」寫下你的解讀，**至少寫一項限制**。注意不要用「導致」「造成」這種因果用語——風險中心會抓出來。', target: 'evidence-edit', advance: 'next' },
      { title: '回到來源', body: '任何人看到這個證據，都可以按「回到來源」打開原始結果，自己檢查。', target: 'evidence-source', advance: 'next' },
      { title: '第六關完成！', body: '最後一關：把案件寫成報告。', advance: 'next' },
    ],
  },
  {
    id: 'report', title: '關卡 7　結案報告', subtitle: '產生一份可以交出去的報告', icon: '📄', xp: 200, badge: '結案偵探', needsCase: true,
    steps: [
      { title: '報告', body: '報告會把問題、資料、清理紀錄、證據、統計、風險與重現資訊整理在一起。', route: '/reports', advance: 'next' },
      { title: '建立報告', body: '', target: 'report-new', advance: 'click', task: '點「新報告」' },
      { title: '章節', body: '8 個章節可以隱藏、排序、加文字、挑證據。**「風險與限制」和「重現資訊」不能隱藏**——一份可信的報告一定要說明哪裡可能有問題。', advance: 'appear', appear: 'report-sections', task: '等待報告出現…' },
      { title: '章節編輯', body: '展開「編輯文字與證據」可以補充說明，或改成自選證據。', target: 'report-sections', advance: 'next' },
      { title: '即時預覽', body: '右邊就是報告的樣子。數字都來自加入證據時的快照。', target: 'report-preview', advance: 'next' },
      { title: '產生 HTML', body: '產生後的檔案可以離線開啟，也可以列印成 PDF。', target: 'report-render', advance: 'click', task: '點「產生 HTML」' },
      { title: '開啟或列印', body: '', advance: 'appear', appear: 'report-open', task: '產生中…' },
      { title: '列印成 PDF', body: '點「開啟／列印成 PDF」會在新分頁打開報告，按右上角的按鈕就能存成 PDF。', target: 'report-open', advance: 'next' },
      { title: '🎉 全部通關！', body: '你完成了一次完整的資料調查：**開案 → 掃描 → 修正 → 抓洩漏 → 驗證 → 證據 → 報告**。\n\n接下來可以試試機器學習頁面的 AutoML 和 SHAP，或是切到專業模式自由探索。', advance: 'next' },
    ],
  },
]

export const TOTAL_XP = CHAPTERS.reduce((s, c) => s + c.xp, 0)
