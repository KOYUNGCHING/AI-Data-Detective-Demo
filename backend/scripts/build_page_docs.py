"""Generate knowledge/docs/pages/*.md from frontend/src/help/content.ts + step lists below (run after changing help text).

    python backend/scripts/build_page_docs.py
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "frontend/src/help/content.ts"
OUT = ROOT / "backend/app/knowledge/docs/pages"

PATH = {"overview": "/", "tutorial": "/tutorial", "dashboard": "/dashboard", "workflows": "/workflows", "settings": "/settings",
        "cases": "/cases", "case": "/cases", "data": "/data", "profile": "/profile", "cleaning": "/cleaning", "eda": "/eda",
        "statistics": "/statistics", "sql": "/sql", "python": "/python", "features": "/features", "ml": "/ml", "evidence": "/evidence",
        "risks": "/risks", "reports": "/reports"}
STEPS = {
    "overview": ["左側選單最上面點「總覽」。", "看目前資料集、案件進度、未處理風險與最近的證據。", "從「開始範例案件」或「教學關卡」入門。"],
    "tutorial": ["頂端按「🎮 教學」。", "選一個關卡開始，畫面會變暗，只留下要操作的地方。", "照任務卡說明點按；按「下一步」或完成指定動作後自動前進。"],
    "dashboard": ["左側「Dashboard」→「新 Dashboard」。", "切到「編輯」，按「＋ 加入元件」打開右側抽屜，選 6 種元件之一（證據、圖表、KPI、SQL 表格、文字、風險摘要）。",
                  "拖標題列移動、拖右下角縮放；方向鍵移動、Shift＋方向鍵縮放；Ctrl+Z／Ctrl+Y 復原重做。", "上方篩選只影響即時元件；按「發布」保存版本，「匯出 HTML／列印」輸出。"],
    "workflows": ["選好資料集與已處理過的版本，到「流程」按「記錄」。", "選目標資料集 →「比對欄位」，缺的欄位用下拉選單對應。", "預覽沒問題後勾選確認 →「執行」，進度會顯示在執行紀錄。"],
    "settings": ["在 backend/.env 設 ADD_AUTH_MODE=local 才會有帳號模式。", "「成員與紀錄」→ 產生邀請連結（只顯示一次、7 天內有效、只能用一次）。", "在成員表改角色；操作紀錄列出每個會改變資料的請求。"],
    "cases": ["左側「案件」→「新案件」，填調查問題、案件類型、目標欄位與假設。", "或按範例案件（例如台北租屋調查案）一鍵開始。"],
    "case": ["打開案件首頁，照「下一步」提示依序完成：品質 → 清理 → 探索 → 驗證 → 證據 → 報告。", "在「結論」欄寫下回答調查問題的一段話，報告摘要會用到。"],
    "data": ["左側「資料集」→ 上傳檔案（CSV、Excel、JSON、Parquet）。", "頂端的資料集與版本選單決定所有頁面使用哪一份資料。", "每個版本都可以下載或切換回去。"],
    "profile": ["選好資料集後到「Profiling 與品質」。", "看每欄的型態、缺值、唯一值與分佈；下方列出自動找到的品質問題。"],
    "cleaning": ["到「Cleaning Studio」選一種操作與欄位。", "先按「預覽」看影響幾列、前後對照。", "確認後按「套用」，會產生新版本並設為目前版本。"],
    "eda": ["到「Auto EDA」，可選目標欄位。", "按執行，產生分布、相關、雙變量圖。", "重要的圖按「＋ 證據」加入案件。"],
    "statistics": ["到「統計檢定」，用「方法選擇器」描述研究問題與變數型態。", "選建議的方法、填欄位後執行。", "看 p 值、效果量、信賴區間、假設檢查與診斷圖；重要結果按「＋ 證據」。"],
    "sql": ["到「SQL Editor」，資料表叫 data。", "寫唯讀查詢（SELECT／WITH）後按執行；結果最多顯示 5000 列。", "查詢歷史在右側。"],
    "python": ["到「Python Editor」，資料已載入為 df（唯讀副本）。", "用 print() 或讓最後一行是表格／圖來顯示結果。", "要保存資料用 save_dataframe(frame, '名稱')，再按「存成新版本」並確認。"],
    "features": ["到「特徵工程」，按「自動建議」或手動選轉換。", "按「預覽」檢查新欄位與洩漏警告。", "按「建立特徵集」；訓練時在「特徵集」選它。"],
    "ml": ["到「機器學習」，選任務（分類／迴歸／分群／異常偵測）、目標、特徵與模型。", "設定驗證協定（切分方式、折數、seed）後「建立並開始訓練」。",
           "比較實驗；AutoML 區塊可以產生搜尋計畫、核准後執行，最後只做一次最終測試。", "實驗詳細頁按「計算 SHAP」看模型解釋。"],
    "evidence": ["在任何結果上按「＋ 證據」。", "到「證據板」寫主張、立場（支持／反駁／不確定）、解讀與限制。", "「回到來源」可以打開原始結果。"],
    "risks": ["到「風險中心」按「重新掃描」。", "每個問題都有為什麼重要、建議、如何確認；可以「預覽建議修正」再「套用修正」。", "決定保留的問題要寫理由，會進到報告的限制。"],
    "reports": ["到「報告」→「新報告」，選案件。", "預覽並調整章節。", "按「產生 HTML」，打開後可以列印成 PDF。"],
}
LINE = re.compile(r"^\s{2}(\w+): \{ guidedLabel: '([^']*)', purpose: '([^']*)', when: '([^']*)', pitfalls: \[(.*?)\](?:, terms: \[(.*?)\])? \},?$")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    n = 0
    for line in SRC.read_text(encoding="utf-8").splitlines():
        m = LINE.match(line)
        if not m:
            continue
        key, label, purpose, when, pit, _terms = m.groups()
        pits = [p.strip().strip("'") for p in re.findall(r"'([^']*)'", pit)]
        steps = STEPS.get(key, [])
        body = (f"---\ntitle: {label}\ntags: [頁面, {key}]\npage: {PATH.get(key, '/')}\nupdated: generated\n---\n"
                f"## 這頁可以做什麼\n{purpose}\n\n## 什麼時候用\n{when}\n\n## 操作步驟\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
                + "\n\n## 常見錯誤\n" + "\n".join(f"- {p}" for p in pits) + "\n")
        (OUT / f"{key}.md").write_text(body, encoding="utf-8")
        n += 1
    print(f"wrote {n} page docs")


if __name__ == "__main__":
    main()
