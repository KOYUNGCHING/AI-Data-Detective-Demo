"""Pre-training check (spec §95 R-10): warn before a model is trained on data that will make it look wrong.

Same judgements as the risk center (data_engine.leakage, profiling) and the ML coach (ml.diagnostics), applied to the
target and features the user is about to train with. Nothing here blocks training by itself; the UI asks the user to
confirm when an issue has severity "error", and leakage suspects are unticked by default.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select

from ..data_engine.leakage import target_reconstruction, target_separation
from ..data_engine.profiling import profile_dataframe
from ..data_engine.utils import is_numeric, to_jsonable
from ..storage import datasets as svc
from ..storage.db import Case, RiskFinding, session_scope
from ..storage.scope import get_scoped
from .diagnostics import leakage_suspects, target_sentinels


def _issue(code: str, severity: str, title: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"code": code, "severity": severity, "title": title, "detail": detail, **extra}


def preflight(dataset_id: str, version_id: str | None, task_type: str, target: str | None, features: list[str],
              case_id: str | None = None) -> dict[str, Any]:
    v, df = svc.load_df(dataset_id, version_id)
    issues: list[dict[str, Any]] = []
    leaking: dict[str, str] = {}
    feats = [f for f in features if f in df.columns and f != target]
    supervised = task_type in ("classification", "regression")
    if supervised and target in df.columns:
        y = df[target]
        miss = float(y.isna().mean())
        if miss > 0:
            issues.append(_issue("TARGET_MISSING", "info", f"目標「{target}」有 {miss:.1%} 缺值", "這些列會在訓練時被排除。"))
        if task_type == "regression" and not is_numeric(y):
            issues.append(_issue("TARGET_NOT_NUMERIC", "error", f"目標「{target}」不是數值，不能做迴歸",
                                 "先在 Cleaning Studio 轉換型別（或抽取數字並換算單位），或改成分類任務。", action={"page": "/cleaning"}))
        elif task_type == "regression":
            sent = target_sentinels(y)
            if sent:
                vals = "、".join(f"{x['value']:,.0f}（{x['count']} 列）" for x in sent["values"]) or f"{sent['extreme_rows']} 個極端值"
                issues.append(_issue("TARGET_SENTINEL", "error", f"目標「{target}」有代號值或極端值：{vals}",
                                     "這些值多半代表「未知／輸入錯誤」，會讓誤差被少數幾列主導；先在風險中心標成缺值或修正。",
                                     action={"page": "/risks"}, evidence=to_jsonable(sent)))
        # leakage: rebuild the target from the chosen features (same rule as the risk center) + name / correlation rules
        hits = target_reconstruction(df, feats, target) if task_type == "regression" else target_separation(df, feats, target)
        for h in hits:
            leaking[h["column"]] = "可以用這個欄位（和其他欄位）重建目標" + (f"（{h.get('op', '')} {h.get('other', '')}）".replace("（ ）", "") if h.get("other") else "")
        for sus in leakage_suspects(df, feats, target, None):
            if sus["feature"] not in leaking and "name_pattern" in sus:
                leaking[sus["feature"]] = sus["name_pattern"]
            elif sus["feature"] not in leaking and "correlation" in sus:
                issues.append(_issue("HIGH_CORRELATION", "warning", f"「{sus['feature']}」和目標幾乎完全相關（r = {sus['correlation']}）",
                                     "請確認它不是由答案算出來、而且預測時拿得到。"))
        if leaking:
            issues.append(_issue("LEAKAGE_SUSPECT", "error", "可能洩漏答案的特徵：" + "、".join(leaking),
                                 "由目標算出來的欄位在預測時拿不到，模型分數會虛高。已預設取消勾選。", features=leaking))
        if task_type == "classification":
            share = y.dropna().astype(str).value_counts(normalize=True)
            if len(share) >= 2 and share.min() < 0.15:
                issues.append(_issue("CLASS_IMBALANCE", "warning", f"類別不平衡（最少的類別只有 {share.min():.1%}）",
                                     "請看 macro-F1、PR-AUC，不要看 accuracy；切分用 Stratified K-Fold。"))
    # data quality of the columns that will be used
    used = set(feats) | ({target} if target else set())
    dq = [i for i in profile_dataframe(df[[c for c in df.columns if c in used]], v.semantic_overrides or {})["quality_issues"]
          if i.get("severity") in ("error", "warning")]
    if dq:
        cols = sorted({i.get("column") for i in dq if i.get("column")})
        issues.append(_issue("DATA_QUALITY", "warning", f"使用的欄位還有 {len(dq)} 個資料品質問題" + (f"（{'、'.join(cols[:6])}…）" if len(cols) > 6 else f"（{'、'.join(cols)}）" if cols else ""),
                             "例如單位混用、型別不一致、是／否寫法不一；建議先到風險中心處理。", action={"page": "/risks"},
                             examples=[i.get("message_zh") or i["message"] for i in dq[:4]]))
    if case_id:
        with session_scope() as s:
            get_scoped(s, Case, case_id, "Case")  # only the caller's own cases
            open_ = list(s.scalars(select(RiskFinding).where(RiskFinding.case_id == case_id, RiskFinding.status == "open",
                                                              RiskFinding.severity.in_(["error", "blocked"]))))
        if open_:
            issues.append(_issue("OPEN_RISKS", "warning", f"案件還有 {len(open_)} 個未處理的錯誤級風險", "在風險中心處理後再訓練，結果比較可靠。",
                                 action={"page": "/risks"}))
    order = {"error": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda i: order[i["severity"]])
    return {"version_id": v.id, "issues": issues, "leakage_features": list(leaking), "blocking": any(i["severity"] == "error" for i in issues),
            "rows": int(len(df)), "note": "這些是提醒；你可以在了解風險後仍然訓練。"}


