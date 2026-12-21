"""Traditional-Chinese wording for statistical results (spec §95 R-02 for the statistics engine).

statistics.py / stats_extra.py build their sentences in English (tests and the agent prompts rely on that wording).
`_result()` passes them through `localize()`: `interpretation` and `limitations` become Chinese, the English
originals are kept as `interpretation_en` / `limitations_en`, and assumption names get Chinese labels.
Anything not recognised stays as it was, so a new English sentence is never lost — only left untranslated.
"""
from __future__ import annotations

import re
from typing import Any

EFFECT = [
    (r"a non-zero correlation", "兩者有相關"),
    (r"a difference in means", "兩組平均數不同"),
    (r"at least one group mean differing", "至少有一組的平均數不同"),
    (r"at least one group's distribution differing", "至少有一組的分布不同"),
    (r"an association between the (?:two )?variables", "兩個變數有關聯"),
    (r"a difference in distributions", "兩組分布不同"),
    (r"a paired shift", "配對前後有差異"),
    (r"a mean paired difference", "配對差異的平均不為 0"),
    (r"a difference in proportions", "兩組比例不同"),
    (r"a proportion different from p0", "比例與 p0 不同"),
    (r"a mean different from (\S+)", r"平均數不等於 \1"),
    (r"a change in the proportion of '(.+?)'", r"「\1」的比例有改變"),
]

SENTENCES = {
    "Correlation measures association only; it does not establish causation.": "相關只描述關聯，不能證明因果。",
    "A non-significant result means the data do not provide enough evidence of an effect — not that there is no effect.":
        "不顯著代表資料沒有提供足夠的證據，不代表沒有效果。",
    "Group differences are associations unless groups were randomly assigned.": "除非組別是隨機分派的，組間差異只代表關聯，不代表因果。",
    "Sensitive to outliers.": "容易受極端值影響。",
    "Ties reduce precision.": "相同值（ties）多時精確度會下降。",
    "Assumes independent observations.": "假設每筆觀察彼此獨立。",
    "Assumes independent observations between and within groups.": "假設組內與組間的觀察都彼此獨立。",
    "Rows must represent matched pairs.": "每一列必須是同一對象的配對資料。",
    "Rows must represent matched pairs; zero differences are dropped.": "每一列必須是配對資料；差值為 0 的列會被排除。",
    "Tests distribution shift, not specifically a difference in medians.": "檢定的是分布位移，不單純是中位數的差異。",
    "Rank-based: compares distributions, not means.": "以排名為基礎：比較的是分布，不是平均數。",
    "Compares mean ranks, not means.": "比較的是平均排名，不是平均數。",
    "Omitted variables can bias coefficients.": "沒有放進模型的變數可能讓係數偏誤。",
    "AUC is in-sample; use the ML workspace for out-of-sample validation.": "AUC 是用同一份資料算的；要驗證預測能力請用機器學習頁的交叉驗證。",
    "Only discordant pairs carry information.": "只有前後不一致的配對提供資訊。",
    "Standard errors are heteroskedasticity-robust (HC3).": "標準誤使用異質變異穩健版本（HC3）。",
    "The CI assumes independent observations; it reflects sampling uncertainty only.": "信賴區間假設觀察彼此獨立，只反映抽樣的不確定性。",
    "Some groups have fewer than 3 observations; pairwise comparisons would be unreliable.": "有些組別不到 3 筆觀察，兩兩比較不可靠。",
    "Assumes equal variances; with unequal variances use Games-Howell.": "假設各組變異數相同；變異數不同時請改用 Games-Howell。",
    "The test could not produce a p-value.": "這個檢定無法算出 p 值。",
    " ANOVA does not say which groups differ; use post-hoc tests.": "ANOVA 只說明至少有一組不同；要知道是哪幾組，需要做事後比較。",
    " Use Games-Howell for pairwise comparisons.": "兩兩比較請用 Games-Howell。",
    " Use Dunn's test for pairwise comparisons.": "兩兩比較請用 Dunn 檢定。",
    "Coefficients describe conditional associations, not causal effects.": "係數描述的是控制其他變數後的關聯，不是因果效果。",
}

PATTERNS: list[tuple[str, Any]] = [
    (r"p = (\S+) < α = ([\d.]+): statistically significant evidence of (.+?)\.", lambda m: f"p = {m[1]} < α = {m[2]}：達統計顯著，有證據顯示{_effect(m[3])}。"),
    (r"p = (\S+) ≥ α = ([\d.]+): insufficient evidence of (.+?)\. This does not show that there is no effect\.",
     lambda m: f"p = {m[1]} ≥ α = {m[2]}：未達統計顯著，沒有足夠證據顯示{_effect(m[3])}（這不代表沒有差異或沒有效果）。"),
    (r"(Strong|Moderate|Weak|Negligible) (positive|negative) association \(r = (\S+)\)\. ",
     lambda m: f"{ {'Strong': '強', 'Moderate': '中等', 'Weak': '弱', 'Negligible': '幾乎沒有的'}[m[1]] }{'正' if m[2] == 'positive' else '負'}相關（r = {m[3]}）。"),
    (r"Mean difference (\S+)\. ", lambda m: f"平均數差 {m[1]}。"),
    (r"Mean (\S+) \(SD (\S+)\); (\S+) CI for the mean \[(\S+), (\S+)\]\.", lambda m: f"平均 {m[1]}（標準差 {m[2]}）；平均數的 {m[3]} 信賴區間 [{m[4]}, {m[5]}]。"),
    (r"Observed proportion (\S+) vs p0 = (\S+)\. ", lambda m: f"觀察到的比例 {m[1]}，比較基準 p0 = {m[2]}。"),
    (r"R² = (\S+) \(adj\. (\S+)\)\. ", lambda m: f"R² = {m[1]}（調整後 {m[2]}）。"),
    (r"(\d+) of (\d+) pairs differ after adjustment \((.+?)\): (.+)\.$", lambda m: f"校正（{m[3]}）後，{m[2]} 組配對中有 {m[1]} 組有差異：{m[4].replace(' vs ', ' 對 ')}。"),
    (r"The omnibus test was significant, but no single pair differs after adjustment \((.+?)\)\.", lambda m: f"整體檢定顯著，但校正（{m[1]}）後沒有任何一組配對有差異。"),
    (r"Odds ratios describe how the odds of '(.+?)' change per unit \(or vs the reference category\), holding the other terms fixed\. ",
     lambda m: f"勝算比描述在其他變數固定時，每增加一單位（或相對參考類別）「{m[1]}」的勝算如何改變。"),
    (r"Discrimination on the same data: AUC = (\S+)\.", lambda m: f"在同一份資料上的區辨力：AUC = {m[1]}。"),
    (r"Variances differ \(Levene\), so the classic ANOVA p-value may be off; Welch's ANOVA and Kruskal-Wallis are shown as robustness checks and agree with it\.",
     lambda m: "各組變異數不同（Levene），傳統 ANOVA 的 p 值可能不準；Welch's ANOVA 與 Kruskal-Wallis 作為穩健性檢查，結論一致。"),
    (r"Variances differ \(Levene\), so the classic ANOVA p-value may be off; Welch's ANOVA and Kruskal-Wallis are shown as robustness checks — they disagree with it, so trust them over the classic F-test\.",
     lambda m: "各組變異數不同（Levene），傳統 ANOVA 的 p 值可能不準；Welch's ANOVA 與 Kruskal-Wallis 的結論不同，請以它們為準。"),
]

ASSUMPTIONS = {
    "Equal variances (Levene)": "變異數同質（Levene）", "Equal variances": "變異數同質", "Normality within groups": "各組常態性",
    "Independent samples": "樣本獨立", "Independent observations": "觀察獨立", "Monotonic relationship": "單調關係",
    "Similar distribution shapes": "分布形狀相近", "Expected counts ≥ 5": "期望次數 ≥ 5", "Paired observations": "配對觀察",
    "Enough discordant pairs": "不一致配對夠多", "No severe multicollinearity (VIF<10)": "沒有嚴重共線性（VIF<10）",
    "No (quasi-)separation": "沒有（準）完全分離", "Linearity in the log-odds": "對數勝算呈線性", "Linearity": "線性",
    "Linearity & homoscedasticity": "線性與變異數一致", "Constant variance (Breusch-Pagan)": "殘差變異數一致（Breusch-Pagan）",
    "Residual normality (Jarque-Bera)": "殘差常態性（Jarque-Bera）", "Events per variable ≥ 10": "每個變數至少 10 個事件",
    "Fixed margins / independent observations": "邊際固定／觀察獨立", "≥5 successes and failures per group": "每組成功與失敗各 ≥ 5",
    "Symmetric differences": "差值分布對稱",
}
DETAILS = {
    "Too few observations to test": "觀察太少，無法檢定", "Not required by Welch's ANOVA": "Welch's ANOVA 不需要這個假設",
    "Assumed from study design": "由研究設計決定", "Otherwise prefer Fisher's exact test": "不符合時改用 Fisher 精確檢定",
    "Each row must be the same subject measured twice": "每一列必須是同一對象的兩次測量", "Huge standard errors indicate separation": "標準誤極大代表有分離問題",
    "Check numeric predictors (e.g. binned plots)": "請檢查數值預測變數（例如分箱圖）", "Exact test; no large-sample assumption": "精確檢定，不需要大樣本假設",
    "Fairly robust for moderate group sizes; see Q-Q / Kruskal-Wallis": "各組樣本中等以上時相當穩健；可參考 Q-Q 圖或 Kruskal-Wallis",
    "Needed to read it as a difference in medians": "要解讀成中位數差異才需要",
    "Check the scatter plot; Pearson only captures linear association": "請看散布圖；Pearson 只捕捉線性關聯",
    "Spearman captures monotonic association; check the scatter plot": "Spearman 捕捉單調關聯；請看散布圖",
    "Check per-group distributions; ANOVA is fairly robust for large balanced groups": "請看各組分布；各組大且平衡時 ANOVA 相當穩健",
}
DETAIL_PATTERNS: list[tuple[str, str]] = [
    (r" — not normal; with n≥30 mean-based tests are usually robust, but inspect the distribution or compare with a rank-based test \(Mann-Whitney / Kruskal-Wallis\)",
     "：不符合常態；n≥30 時以平均數為基礎的檢定通常仍穩健，但請檢查分布，或與排名檢定（Mann-Whitney／Kruskal-Wallis）比較"),
    (r" — not normal and n<30: prefer a rank-based test", "：不符合常態且 n<30，建議改用排名檢定"),
    (r" — Welch's test does not assume equal variances", "（Welch 檢定不需要變異數相同）"),
    (r" — does not assume equal variances", "（不需要變異數相同）"),
]


def _effect(en: str) -> str:
    for pat, zh in EFFECT:
        if re.fullmatch(pat, en):
            return re.sub(pat, zh, en)
    return en


def zh_text(text: str) -> str:
    if not text:
        return text
    out = text
    for pat, fn in PATTERNS:
        out = re.sub(pat, fn, out)
    for en, zh in sorted(SENTENCES.items(), key=lambda kv: -len(kv[0])):
        out = out.replace(en, zh)
    return out.replace("。 ", "。").strip()


def localize(res: dict[str, Any]) -> dict[str, Any]:
    res["interpretation_en"] = res.get("interpretation")
    res["limitations_en"] = list(res.get("limitations") or [])
    res["interpretation"] = zh_text(res.get("interpretation") or "")
    res["limitations"] = [zh_text(x) for x in res.get("limitations") or []]
    for a in res.get("assumptions") or []:
        name = a.get("name") or ""
        m = re.fullmatch(r"Normality \((.+)\)", name)
        a["name_en"] = name
        a["name"] = f"常態性（{m[1]}）" if m else re.sub(r"^Omnibus test \((.+)\)$", r"整體檢定（\1）", ASSUMPTIONS.get(name, name))
        det = a.get("detail")
        if isinstance(det, str):
            det = DETAILS.get(det, det)
            for pat, zh in DETAIL_PATTERNS:
                det = re.sub(pat, zh, det)
            a["detail"] = det
    return res
