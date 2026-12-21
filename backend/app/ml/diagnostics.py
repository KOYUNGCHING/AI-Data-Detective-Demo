"""Deterministic model diagnostics for the ML coach (AGENT_SPEC §11).

Every finding carries the numbers it is based on, advice, and (where possible) a one-click action that the user approves.
No language model is involved: the coach's advice is the same with or without an LLM.
"""
from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd

SEVERITY = {"error": 0, "warning": 1, "info": 2}
SENTINELS = {9999999, 999999, 99999, 9999, -1, -9, -99, -999, -9999}
ORDER = ["TARGET_SENTINEL", "LEAKAGE_SUSPECT", "NO_BETTER_THAN_BASELINE", "OVERFITTING", "UNDERFITTING", "CLASS_IMBALANCE",
         "TOO_FEW_ROWS", "SKEWED_TARGET", "HIGH_CARDINALITY", "UNSTABLE_CV", "UNTUNED"]


def _f(x: Any) -> float | None:
    try:
        v = float(x)
        return v if np.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _finding(code: str, severity: str, title: str, evidence: dict[str, Any], advice: list[str], actions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"code": code, "severity": severity, "title": title, "evidence": evidence, "advice": advice, "actions": actions or []}


def target_sentinels(y: pd.Series) -> dict[str, Any] | None:
    y = pd.to_numeric(y, errors="coerce").dropna()
    if len(y) < 20:
        return None
    q1, q3 = y.quantile(0.25), y.quantile(0.75)
    iqr = (q3 - q1) or (abs(q3) or 1.0)
    far = y[(y > q3 + 10 * iqr) | (y < q1 - 10 * iqr)]
    counts = y.value_counts()
    codes = [{"value": float(v), "count": int(n)} for v, n in counts.items() if (v in SENTINELS or v in far.values) and n >= 2]
    share = float(len(far) / len(y))
    if not codes and share <= 0.01:
        return None
    return {"values": codes[:5], "extreme_share": round(share, 4), "extreme_rows": int(len(far)), "q3": float(q3)}


def _tokens(name: str) -> set[str]:
    return {t for t in re.split(r"[_\W]+", name.lower()) if len(t) >= 3}


def leakage_suspects(df: pd.DataFrame, features: list[str], target: str, importance: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    y = pd.to_numeric(df[target], errors="coerce") if target in df.columns else None
    t_tok = _tokens(target)
    for f in features:
        if f not in df.columns or f == target:
            continue
        ev: dict[str, Any] = {}
        if y is not None and pd.api.types.is_numeric_dtype(df[f]):
            ok = y.notna() & df[f].notna()
            if ok.sum() > 10 and df[f][ok].nunique() > 1:
                r = float(np.corrcoef(df[f][ok], y[ok])[0, 1])
                if np.isfinite(r) and abs(r) > 0.98:
                    ev["correlation"] = round(r, 4)
        tok = _tokens(f)
        if ({"per", "ratio", "rate", "pct"} & set(re.split(r"[_\W]+", f.lower()))) and (tok & t_tok):
            ev["name_pattern"] = f"「{f}」看起來是用「{target}」算出來的（{'、'.join(sorted(tok & t_tok))}／per、ratio、rate）"
        if ev:
            out[f] = {"feature": f, **ev}
    imp = [x for x in (importance or []) if _f(x.get("importance")) and _f(x["importance"]) > 0]
    total = sum(_f(x["importance"]) or 0 for x in imp)
    if total > 0:
        top = max(imp, key=lambda x: _f(x["importance"]) or 0)
        share = (_f(top["importance"]) or 0) / total
        if share > 0.6:
            out.setdefault(top["feature"], {"feature": top["feature"]})["importance_share"] = round(share, 3)
    return list(out.values())


def diagnose(exp: dict[str, Any], df: pd.DataFrame | None) -> list[dict[str, Any]]:
    """`exp` is api.ml.exp_dict(); `df` is the experiment's dataset version (None → data rules are skipped)."""
    task, cfg = exp.get("task_type"), exp.get("config") or {}
    m = exp.get("metrics") or {}
    val, tr, base, std = m.get("validation") or {}, m.get("train") or {}, m.get("baseline") or {}, m.get("validation_std") or {}
    target, features = cfg.get("target"), list(cfg.get("features") or [])
    pm = cfg.get("primary_metric") or ("rmse" if task == "regression" else "f1_macro")
    eid = exp["id"]
    out: list[dict[str, Any]] = []
    if task not in ("regression", "classification"):
        return out
    if df is not None and target in df.columns and task == "regression":
        sent = target_sentinels(df[target])
        if sent:
            vals = "、".join(f"{v['value']:,.0f}（{v['count']} 列）" for v in sent["values"]) or f"{sent['extreme_rows']} 個極端值"
            out.append(_finding("TARGET_SENTINEL", "error", f"目標欄「{target}」有代號值或極端值：{vals}", sent,
                                ["這些值多半是「未知／輸入錯誤」的代號，不是真的數字；它們會讓誤差被少數幾列主導。",
                                 "先到風險中心把它們標成缺值或修正，再重新訓練。"],
                                [{"tool": "open_page", "title": "前往風險中心處理", "args": {"page": "/risks"}}]))
    if df is not None and target in df.columns:
        sus = leakage_suspects(df, features, target, m.get("feature_importance"))
        if sus:
            names = [s["feature"] for s in sus]
            # a name that looks derived from the target, or one feature dominating the model, is strong evidence;
            # a very high correlation alone may just be a genuinely strong predictor, so it is a warning to verify
            strong = any("name_pattern" in s or "importance_share" in s for s in sus)
            title = f"可能洩漏答案的特徵：{'、'.join(names)}" if strong else f"和目標幾乎完全相關的特徵（請確認不是由答案算出）：{'、'.join(names)}"
            out.append(_finding("LEAKAGE_SUSPECT", "error" if strong else "warning", title, {"suspects": sus},
                                ["由目標算出來的欄位在預測時拿不到，模型分數會虛高，上線後就失準。",
                                 "移除這些特徵後重新訓練，比較兩次的分數。"],
                                [{"tool": "clone_experiment", "title": f"移除 {'、'.join(names)} 後重新訓練",
                                  "args": {"experiment_id": eid, "drop_features": names, "name": f"{exp.get('name', eid)}（移除疑似洩漏特徵）"}}]))
    if task == "regression":
        v, b = _f(val.get("rmse")), _f(base.get("rmse"))
        if v is not None and b is not None and v >= b * 0.99:
            out.append(_finding("NO_BETTER_THAN_BASELINE", "error", "模型沒有比「直接猜平均」更好",
                                {"validation_rmse": v, "baseline_rmse": b},
                                ["先處理上面的資料問題（代號值、洩漏），再看模型。", "換非線性模型（隨機森林、梯度提升）或加入更有資訊的特徵。"],
                                [{"tool": "propose_automl_plan", "title": "產生 AutoML 快速搜尋計畫", "args": {"experiment_id": eid, "budget": "quick"}}]))
    else:
        v, b = _f(val.get("f1_macro")), _f(base.get("f1_macro"))
        if v is not None and b is not None and v <= b + 0.01:
            out.append(_finding("NO_BETTER_THAN_BASELINE", "error", "模型沒有比「全部猜多數類別」更好", {"validation_f1_macro": v, "baseline_f1_macro": b},
                                ["檢查類別是否極度不平衡、特徵是否有資訊。", "試試 class_weight=balanced 或樹模型。"]))
    gap_key = "r2" if task == "regression" else "f1_macro"
    trv, vav = _f(tr.get(gap_key)), _f(val.get(gap_key))
    limit = 0.15 if task == "regression" else 0.10
    if trv is not None and vav is not None and trv - vav > limit:
        out.append(_finding("OVERFITTING", "warning", f"過擬合：訓練 {gap_key} {trv:.3f}，驗證只有 {vav:.3f}",
                            {"train": trv, "validation": vav, "gap": round(trv - vav, 4)},
                            ["降低模型複雜度：限制樹深（max_depth）、提高 min_samples_leaf、加強正則化。", "減少特徵或增加資料。"]))
    low = 0.3 if task == "regression" else 0.5
    if trv is not None and vav is not None and trv < low and vav < low and abs(trv - vav) < 0.05:
        out.append(_finding("UNDERFITTING", "warning", f"欠擬合：訓練與驗證的 {gap_key} 都偏低（{trv:.3f}／{vav:.3f}）",
                            {"train": trv, "validation": vav}, ["模型太簡單或特徵沒有資訊：試非線性模型、交互作用特徵、調參。"],
                            [{"tool": "propose_automl_plan", "title": "產生 AutoML 快速搜尋計畫", "args": {"experiment_id": eid, "budget": "quick"}}]))
    if task == "classification" and df is not None and target in df.columns:
        share = df[target].value_counts(normalize=True)
        if len(share) >= 2 and float(share.min()) < 0.15 and pm == "accuracy":
            out.append(_finding("CLASS_IMBALANCE", "warning", f"類別不平衡（最少的類別只有 {share.min():.1%}），而主要指標是 accuracy",
                                {"class_share": {str(k): round(float(v), 4) for k, v in share.items()}},
                                ["改看 F1、PR-AUC；accuracy 在不平衡時會誤導。", "使用 class_weight=balanced 與分層切分。"]))
    dev_rows = (exp.get("repro") or {}).get("dev_rows") or (len(df) if df is not None else None)
    if dev_rows and features and dev_rows < 10 * len(features):
        out.append(_finding("TOO_FEW_ROWS", "warning", f"資料列數（{dev_rows}）不到特徵數（{len(features)}）的 10 倍",
                            {"rows": dev_rows, "features": len(features)}, ["減少特徵，或收集更多資料。"]))
    if df is not None and target in df.columns and task == "regression":
        y = pd.to_numeric(df[target], errors="coerce").dropna()
        if len(y) > 20:
            sk = float(y.skew())
            if sk > 2:
                out.append(_finding("SKEWED_TARGET", "info", f"目標欄右偏（偏態 {sk:.2f}）", {"skew": round(sk, 3)},
                                    ["對目標取 log 再訓練，通常能降低少數大值的影響；預測後要轉回原單位。"]))
    if df is not None:
        hc = [{"feature": f, "unique": int(df[f].nunique())} for f in features
              if f in df.columns and not pd.api.types.is_numeric_dtype(df[f]) and df[f].nunique() > 50]
        if hc:
            out.append(_finding("HIGH_CARDINALITY", "info", "類別欄位的不同值太多：" + "、".join(f"{h['feature']}（{h['unique']}）" for h in hc[:4]),
                                {"features": hc}, ["合併少見類別，或用折內 target encoding（特徵工程頁）。"]))
    mv, ms = _f(val.get(pm)), _f(std.get(pm))
    if mv and ms is not None and abs(ms / mv) > 0.2:
        out.append(_finding("UNSTABLE_CV", "info", f"各折分數差很多（{pm} 標準差／平均 = {abs(ms / mv):.2f}）",
                            {"mean": mv, "std": ms}, ["增加折數或重複交叉驗證；結果可能受少數資料影響。"]))
    if not (cfg.get("params") or {}) and (dev_rows or 0) > 1000:
        out.append(_finding("UNTUNED", "info", "使用預設參數，還沒有調參", {"params": {}},
                            ["用 AutoML 快速預算試幾組參數（最終測試集會封存，不會被偷看）。"],
                            [{"tool": "propose_automl_plan", "title": "產生 AutoML 快速搜尋計畫", "args": {"experiment_id": eid, "budget": "quick"}}]))
    out.sort(key=lambda x: (SEVERITY[x["severity"]], ORDER.index(x["code"])))
    return out
