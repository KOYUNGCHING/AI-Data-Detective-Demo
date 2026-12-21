"""One-click example cases (spec §9). Data comes from reproducible synthetic files in data/samples/;
the template gives the question and what to learn, never the answer."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SAMPLES_DIR = Path(__file__).resolve().parents[3] / "data" / "samples"


@dataclass(frozen=True)
class CaseTemplate:
    id: str
    title: str
    file: str
    case_type: str
    objective: str
    target: str | None
    focus_columns: list[str]
    success_criteria: str
    hypotheses: list[str]
    learning_goals: list[str]
    traps: list[str] = field(default_factory=list)
    generator: str = ""

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "case_type": self.case_type, "objective": self.objective,
                "target": self.target, "focus_columns": self.focus_columns, "success_criteria": self.success_criteria,
                "hypotheses": self.hypotheses, "learning_goals": self.learning_goals, "traps": self.traps,
                "sample_file": self.file, "available": (SAMPLES_DIR / self.file).is_file(), "generator": self.generator}


TEMPLATES: dict[str, CaseTemplate] = {t.id: t for t in [
    CaseTemplate(
        id="taipei_rentals", title="台北租屋調查案", file="taipei_rentals_dirty.csv", case_type="predict",
        objective="哪些因素和台北的月租金有關？能不能用房屋條件合理地預估租金？",
        target="monthly_rent", focus_columns=["district", "area", "building_age", "has_elevator", "rooms"],
        success_criteria="清理後的資料沒有未處理的錯誤；行政區差異有檢定與效果量；模型勝過基準且沒有資料洩漏。",
        hypotheses=["不同行政區的平均租金不同", "有電梯的物件租金比較高", "坪數越大租金越高"],
        learning_goals=["找出重複 ID、單位混用（坪／m2）、日期格式與行政區別名", "用 ANOVA 與穩健性檢查比較行政區",
                        "分辨相關與因果：電梯效果可能來自屋齡或行政區", "認出「看起來完美」的洩漏欄位"],
        traps=["有一個欄位是由租金計算出來的，模型分數會好得不合理"],
        generator="python data/samples/generate_dirty_rentals.py",
    ),
    CaseTemplate(
        id="customer_churn", title="顧客流失預測案", file="customer_churn.csv", case_type="predict",
        objective="哪些顧客比較可能流失？分類模型能否比「全部猜不會流失」更好地找出他們？",
        target="Churn", focus_columns=["Tenure_Months", "Monthly_Charges", "Contract", "Support_Calls"],
        success_criteria="說明類別不平衡、選定合適指標（不只看 accuracy）、模型勝過多數類別基準。",
        hypotheses=["月約顧客比年約顧客更容易流失", "客服來電越多越容易流失"],
        learning_goals=["類別不平衡下 accuracy 會騙人", "比較 macro-F1／ROC AUC 與基準", "卡方檢定與效果量"],
        generator="data/samples/generate_samples.py",
    ),
    CaseTemplate(
        id="sales_trend", title="銷售趨勢調查案", file="sales_transactions.csv", case_type="explore",
        objective="銷售額隨時間怎麼變化？不同門市或商品的趨勢一樣嗎？",
        target=None, focus_columns=["Order_Date", "Store", "Product", "Revenue"],
        success_criteria="用 SQL 彙整出時間趨勢與分組比較，並把關鍵圖表放進證據板與報告。",
        hypotheses=["銷售有季節性", "不同門市的平均訂單金額不同"],
        learning_goals=["用 SQL GROUP BY 做時間彙整", "從圖表觀察趨勢，再用檢定確認差異"],
        generator="data/samples/generate_samples.py",
    ),
]}


def list_templates() -> list[dict[str, Any]]:
    return [t.public() for t in TEMPLATES.values()]
