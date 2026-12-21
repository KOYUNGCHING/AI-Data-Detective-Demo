"""Analysis risk radar (spec §11, Epic C4–C6).

Deterministic checks only — no LLM. Each scan re-derives findings from the case's current data version and
the artifacts linked to its dataset, then upserts them by a stable fingerprint:
* new problem               → `open`
* still there               → stays `open` (or stays `dismissed` if the user dismissed it with a reason)
* gone after a fix/rescan   → `resolved` (resolved_by = "rescan")
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import pandas as pd
from sqlalchemy import select

from ..core.errors import AppError
from ..core.responses import new_id
from ..core.scope import current_user_id
from ..data_engine.leakage import target_reconstruction, target_separation
from ..data_engine.profiling import profile_dataframe
from ..data_engine.utils import is_datetime, is_numeric, to_jsonable
from ..storage import files
from ..storage.db import AnalysisRun, Case, Dataset, DatasetVersion, EvidenceItem, Experiment, RiskFinding, session_scope, utcnow
from ..storage.scope import get_scoped
from .evidence import MODELS

DIMENSIONS = {
    "data_quality": "資料品質", "statistical_validity": "統計有效性", "leakage": "資料洩漏",
    "model_validation": "模型驗證", "explainability": "解釋與用語", "reproducibility": "可重現性",
}
SEVERITY_ORDER = {"blocked": 0, "error": 1, "warning": 2, "info": 3}

# check → (why it matters, how to fix, how to re-validate)
DQ_TEXT: dict[str, tuple[str, str, str]] = {
    "duplicates": ("完全重複的列會讓同一筆資料被算兩次，平均與模型都會偏向它。", "在 Cleaning Studio 用「移除重複列」。", "重新掃描後重複列為 0。"),
    "duplicate_ids": ("同一個 ID 出現多次但內容不同，代表資料來源合併或重複抓取，需要決定保留哪一筆。", "檢查這些 ID 的列，用「移除重複列」並指定 ID 欄位為 subset。", "重新掃描後沒有重複 ID。"),
    "missing": ("缺值會讓某些分析自動丟掉列，樣本可能不再具代表性。", "確認缺值的原因後填補（中位數／眾數）或刪除。", "缺值比例下降到可接受範圍。"),
    "constant": ("只有一個值的欄位不提供任何資訊。", "移除這個欄位。", "欄位不再出現在清單。"),
    "high_cardinality": ("類別太多的欄位做 one-hot 會產生大量稀疏特徵。", "合併稀有類別或改用頻率編碼。", "—"),
    "potential_outliers": ("極端值可能是輸入錯誤，也可能是真實的少數情況。", "先看是哪些值，再決定標記、修正或保留（不要直接刪除）。", "確認處理方式並記錄在限制中。"),
    "boolean_like": ("同一個是／否用了多種寫法，分組時會被當成不同類別。", "在 Cleaning Studio 用「轉換型別 → boolean」。", "重新掃描後只剩一種寫法。"),
    "numbers_with_units": ("數字帶單位（例如 坪 與 m2 混用）時不能直接計算，混用單位還會讓數值不可比較。", "用「抽取數字並換算單位」統一單位。", "欄位變成數值，且單位一致。"),
    "invalid_types": ("大部分是數字、少數不是，代表有輸入錯誤或缺值記號。", "先把缺值記號換成缺值，再轉成數值型別。", "欄位可以完整轉成數值。"),
    "invalid_dates": ("有些日期無法解析，轉換後會變成缺值。", "檢查無法解析的值，必要時指定日期格式。", "轉換後沒有新增缺值。"),
    "mixed_date_formats": ("同一欄混用多種日期格式，自動解析可能把日與月對調。", "用「轉換型別 → datetime」並指定格式。", "重新掃描後只剩一種格式。"),
    "ambiguous_dates": ("像 05-03-2024 的日期可能是 5 月 3 日也可能是 3 月 5 日。", "確認資料來源慣例，轉換時指定日／月順序。", "轉換後日期範圍合理。"),
    "inconsistent_categories": ("只差大小寫或空白的類別會被當成不同組。", "用「統一類別」合併。", "重新掃描後不再出現。"),
    "possible_aliases": ("同一個類別用不同寫法（例如 大安／大安區），分組統計會被拆開。", "確認後用「統一類別」以對照表合併。", "重新掃描後不再出現。"),
}
UNIT_TO_PING = {"坪": 1.0, "ping": 1.0, "m2": 0.3025, "m²": 0.3025, "㎡": 0.3025, "平方公尺": 0.3025, "平米": 0.3025, "sqm": 0.3025}
LEAK_CODES = {"LEAKAGE_DETECTED", "TARGET_DERIVED_FEATURE", "TARGET_LEAKAGE", "HIGH_TARGET_CORRELATION", "TARGET_IN_FEATURES"}
CAUSAL_RE = re.compile(r"(導致|造成|使得|促使|因此(?:提高|降低|增加|減少)|的原因是|\bcaus(?:e|es|ed)\b|\bleads? to\b|\bbecause of\b)", re.I)


def _auto_fix(issue: dict[str, Any]) -> dict[str, Any] | None:
    col, check, d = issue.get("column"), issue["check"], issue.get("details") or {}
    if check == "duplicates":
        return {"method": "drop_duplicates", "params": {}}
    if check == "duplicate_ids" and col:
        return {"method": "drop_duplicates", "params": {"subset": [col], "keep": "first"}}
    if check == "boolean_like" and col:
        return {"method": "convert_type", "params": {"column": col, "target": "boolean"}}
    if check == "numbers_with_units" and col:
        units = list((d.get("units") or {}).keys())
        if units and all(u.lower() in UNIT_TO_PING or u in UNIT_TO_PING for u in units):
            return {"method": "extract_number", "params": {"column": col, "units": {u: UNIT_TO_PING.get(u, UNIT_TO_PING.get(u.lower(), 1.0)) for u in units}},
                    "note": "換算成「坪」（1 m² = 0.3025 坪）。"}
        return None
    if check in ("inconsistent_categories", "possible_aliases") and col:
        mapping: dict[str, str] = {}
        for _key, members in (d.get("examples") or {}).items():
            members = [str(m) for m in members]
            if len(members) > 1:
                canon = max(members, key=len)  # longest spelling, e.g. 大安區 over 大安
                mapping.update({m: canon for m in members if m != canon})
        return {"method": "standardize_categories", "params": {"column": col, "mapping": mapping}} if mapping else None
    if check in ("mixed_date_formats", "ambiguous_dates") and col:
        dayfirst = bool(d.get("day_first_evidence") and not d.get("month_first_evidence"))
        return {"method": "convert_type", "params": {"column": col, "target": "datetime", "dayfirst": dayfirst},
                "note": "請先確認日／月順序再套用（預設依資料中其他日期推斷）。"}
    if check == "constant" and col:
        return {"method": "drop_columns", "params": {"columns": [col]}}
    return None


def _f(fp: str, code: str, dim: str, sev: str, title: str, why: str, rec: str, reval: str,
       scope: dict[str, Any], evidence: dict[str, Any] | None = None, fix: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"fingerprint": fp[:200], "check_code": code, "dimension": dim, "severity": sev, "title": title[:300], "why": why,
            "recommendation": rec, "revalidate": reval, "scope": scope, "evidence": to_jsonable(evidence or {}), "auto_fix": fix}


# ---------------------------------------------------------------- checks
def _data_quality(df: pd.DataFrame, v: DatasetVersion) -> list[dict[str, Any]]:
    out = []
    for i in profile_dataframe(df, v.semantic_overrides or {})["quality_issues"]:
        why, rec, reval = DQ_TEXT.get(i["check"], ("資料品質問題可能影響後續分析。", "在 Cleaning Studio 檢查並處理。", "重新掃描。"))
        col = i.get("column")
        out.append(_f(f"DQ_{i['check'].upper()}:{col or '*'}", f"DQ_{i['check'].upper()}", "data_quality", i["severity"],
                      (f"{col}：" if col else "") + (i.get("message_zh") or i["message"]), why, rec, reval,
                      {"kind": "dataset_version", "id": v.id, "column": col, "dataset_version_id": v.id},
                      {"details": i.get("details") or {}, "message_en": i["message"]}, _auto_fix(i)))
    return out


def _task_for(df: pd.DataFrame, target: str) -> str | None:
    if target not in df.columns:
        return None
    y = df[target].dropna()
    if is_numeric(y) and y.nunique() > 10:
        return "regression"
    return "classification" if y.nunique() >= 2 else None


def _leakage_and_target(df: pd.DataFrame, v: DatasetVersion, target: str | None) -> list[dict[str, Any]]:
    if not target or target not in df.columns:
        return []
    out = []
    cols = [c for c in df.columns if c != target]
    task = _task_for(df, target)
    hits = target_reconstruction(df, cols, target) if task == "regression" else target_separation(df, cols, target)
    for h in hits:
        rel = f"{h['column']} {h.get('op', '')} {h.get('other', '')}".strip()
        out.append(_f(f"LEAK_TARGET_DERIVED:{h['column']}", "LEAK_TARGET_DERIVED", "leakage", "error",
                      f"「{h['column']}」看起來是由目標「{target}」計算出來的",
                      "預測時不會知道這個值；模型會「偷看答案」而得到不真實的高分。",
                      f"不要把「{h['column']}」當特徵（訓練與特徵工程都會阻擋它）；若需要，在報告說明它為什麼被排除。",
                      "重新訓練時此欄位不在特徵中，且模型分數合理。",
                      {"kind": "dataset_version", "id": v.id, "column": h["column"], "dataset_version_id": v.id},
                      {"relation": rel, "r": h.get("r"), "detail": h}))
    if task == "classification":
        share = df[target].dropna().astype(str).value_counts(normalize=True)
        if len(share) >= 2 and share.min() < 0.15:
            out.append(_f(f"MODEL_IMBALANCE:{target}", "MODEL_IMBALANCE", "model_validation", "warning",
                          f"目標「{target}」類別不平衡（最少的類別只占 {share.min():.1%}）",
                          "全部猜多數類別就能得到很高的 accuracy，看起來很好但其實沒用。",
                          "用 macro-F1、ROC AUC 或少數類別的 recall 當主要指標，並和多數類別基準比較；切分用 stratified。",
                          "實驗的主要指標不是 accuracy，且勝過基準。",
                          {"kind": "dataset_version", "id": v.id, "column": target, "dataset_version_id": v.id},
                          {"class_share": share.round(4).to_dict()}))
    return out


def _statistics(s: Any, version_ids: list[str], active_vid: str | None) -> list[dict[str, Any]]:
    out = []
    runs = s.scalars(select(AnalysisRun).where(AnalysisRun.dataset_version_id.in_(version_ids), AnalysisRun.type.like("stat:%"))
                     .order_by(AnalysisRun.created_at)).all() if version_ids else []
    by_version: dict[str, list[AnalysisRun]] = {}
    for r in runs:
        res = r.result or {}
        by_version.setdefault(r.dataset_version_id, []).append(r)
        label = res.get("method") or r.type[5:]
        sc = {"kind": "analysis_run", "id": r.id, "dataset_version_id": r.dataset_version_id}
        failed = [a for a in res.get("assumptions", []) if a.get("passed") is False]
        if failed:
            alt = res.get("alternatives") or []
            out.append(_f(f"STAT_ASSUMPTION:{r.id}", "STAT_ASSUMPTION_VIOLATED", "statistical_validity",
                          "warning", f"{label}：假設未通過（{'、'.join(str(a.get('name')) for a in failed)}）",
                          "檢定的 p 值與信賴區間建立在這些假設上；假設不成立時結論可能不可靠。",
                          ("參考已計算的穩健替代方法：" + "、".join(str(a.get("method")) for a in alt) if alt
                           else "改用不需要這個假設的方法（例如 Welch、Mann-Whitney、Kruskal-Wallis）。"),
                          "穩健方法的結論和原方法一致，或報告中採用穩健方法。", sc,
                          {"failed": failed, "alternatives": alt}))
        n = res.get("sample_size")
        n_min = min(n.values()) if isinstance(n, dict) and n else n
        if isinstance(n_min, (int, float)) and n_min < 30:
            out.append(_f(f"STAT_SMALL_SAMPLE:{r.id}", "STAT_SMALL_SAMPLE", "statistical_validity", "warning",
                          f"{label}：樣本數只有 {int(n_min)}", "小樣本的檢定力低，不顯著不代表沒有差異，顯著也可能不穩定。",
                          "收集更多資料，或報告信賴區間並謹慎解讀。", "—", sc, {"sample_size": n}))
        p = res.get("p_value")
        if isinstance(p, (int, float)) and p < 0.05 and not res.get("effect_size"):
            out.append(_f(f"STAT_NO_EFFECT_SIZE:{r.id}", "STAT_NO_EFFECT_SIZE", "statistical_validity", "info",
                          f"{label}：顯著但沒有效果量", "大樣本時很小的差異也會顯著；需要效果量判斷差異是否有實際意義。",
                          "報告效果量與信賴區間。", "—", sc))
        if r.dataset_version_id != active_vid:
            out.append(_f(f"REPRO_OLD_VERSION_ANALYSIS:{r.id}", "REPRO_ANALYSIS_OLD_VERSION", "reproducibility", "info",
                          f"{label} 是在舊的資料版本上執行的", "清理之後的資料可能得到不同結果。",
                          "在案件目前的資料版本上重跑一次，確認結論不變。", "新版本上有同一個檢定的結果。", sc))
    for vid, rs in by_version.items():
        if len(rs) >= 3:
            sig = sum(1 for r in rs if isinstance((r.result or {}).get("p_value"), (int, float)) and r.result["p_value"] < 0.05)
            out.append(_f(f"STAT_MULTIPLE_TESTING:{vid}", "STAT_MULTIPLE_TESTING", "statistical_validity", "warning",
                          f"同一個資料版本做了 {len(rs)} 次檢定（{sig} 次 p < 0.05）",
                          "檢定做越多次，越可能有幾個「碰巧顯著」。",
                          "事先決定主要假設；對多個檢定的 p 值做 Holm 或 Benjamini-Hochberg 校正，並在報告中說明。",
                          "報告列出所有做過的檢定與校正方法。",
                          {"kind": "dataset_version", "id": vid, "dataset_version_id": vid}, {"tests": len(rs), "significant": sig}))
    return out


def _experiments(s: Any, dataset_id: str, active_vid: str | None, df: pd.DataFrame | None) -> list[dict[str, Any]]:
    out = []
    exps = s.scalars(select(Experiment).where(Experiment.dataset_id == dataset_id).order_by(Experiment.created_at)).all()
    tested = [e for e in exps if (e.repro or {}).get("test_evaluated_at")]
    for e in exps:
        sc = {"kind": "experiment", "id": e.id, "dataset_version_id": e.dataset_version_id}
        if e.status != "completed":
            continue
        for w in e.warnings or []:
            code = str(w.get("code") or "WARNING")
            dim = "leakage" if code in LEAK_CODES or "LEAK" in code else "model_validation"
            sev = w.get("severity") if w.get("severity") in SEVERITY_ORDER else "warning"
            out.append(_f(f"MODEL_{code}:{e.id}:{w.get('feature', '')}", f"MODEL_{code}", dim, sev, f"{e.name}：{w.get('message', code)}",
                          {"OVERFITTING": "訓練分數遠高於驗證分數，模型記住了訓練資料。",
                           "NO_BETTER_THAN_BASELINE": "模型沒有比最簡單的猜法好，代表特徵沒有提供有用資訊或設定有問題。",
                           "IDENTIFIER_FEATURE": "ID 不帶有可推廣的資訊，還可能洩漏資料列身分。"}.get(code, "訓練時的檢查發現這個問題。"),
                          {"OVERFITTING": "加強正則化、降低模型複雜度或增加資料。",
                           "NO_BETTER_THAN_BASELINE": "檢查特徵、目標與切分方式；先確認資料清理完成。",
                           "IDENTIFIER_FEATURE": "把 ID 欄位從特徵中移除。"}.get(code, "依照訊息修正設定後重新訓練。"),
                          "重新訓練後警告消失。", sc, {"warning": w}))
        if active_vid and e.dataset_version_id != active_vid:
            out.append(_f(f"REPRO_EXPERIMENT_OLD_VERSION:{e.id}", "REPRO_EXPERIMENT_OLD_VERSION", "reproducibility", "info",
                          f"實驗 {e.name} 使用舊的資料版本", "清理後的資料可能讓模型表現不同。",
                          "在目前版本上用相同設定重新訓練（可用「複製實驗」）。", "新版本上有對應的實驗。", sc))
        split = (e.config or {}).get("split") or {}
        if df is not None and split.get("strategy") in ("holdout", "kfold", "stratified_kfold"):
            dt_cols = [c for c in df.columns if is_datetime(df[c]) or "date" in str(c).lower()]
            if dt_cols:
                out.append(_f(f"MODEL_RANDOM_SPLIT_WITH_TIME:{e.id}", "MODEL_RANDOM_SPLIT_WITH_TIME", "leakage", "info",
                              f"{e.name}：資料有時間欄位（{dt_cols[0]}），但使用隨機切分",
                              "如果目的是預測未來，隨機切分會讓模型看到「未來」的資料，驗證分數會偏高。",
                              "若要預測未來，改用 timeseries 切分並指定時間欄位；若不是，可以忽略。", "—", sc))
    for t in tested:
        tested_at = datetime.fromisoformat(t.repro["test_evaluated_at"])
        later = [e for e in exps if e.id != t.id and e.created_at > tested_at
                 and (e.config or {}).get("target") == (t.config or {}).get("target")]
        if later:
            out.append(_f(f"MODEL_TEST_REUSE:{t.id}", "MODEL_TEST_REUSE", "model_validation", "warning",
                          f"評估最終測試集（{t.name}）之後又建立了 {len(later)} 個實驗",
                          "看過測試集分數再調整模型，測試集就不再是「沒看過的資料」，分數會過度樂觀。",
                          "以第一次評估的結果作為最終結果；後續的改良需要新的測試資料或新的切分協定。",
                          "報告中說明測試集只使用一次。",
                          {"kind": "experiment", "id": t.id, "dataset_version_id": t.dataset_version_id}, {"later_experiments": [e.id for e in later]}))
    return out


def _wording_and_sources(s: Any, c: Case) -> list[dict[str, Any]]:
    out = []
    items = s.scalars(select(EvidenceItem).where(EvidenceItem.case_id == c.id)).all()
    texts = [("case_conclusion", c.id, "案件結論", c.conclusion or "")]
    texts += [("evidence", e.id, f"證據「{e.title}」", f"{e.claim}\n{e.interpretation}") for e in items]
    for kind, ident, label, text in texts:
        m = CAUSAL_RE.search(text or "")
        if m:
            out.append(_f(f"XAI_CAUSAL_WORDING:{kind}:{ident}", "XAI_CAUSAL_WORDING", "explainability", "warning",
                          f"{label}使用了因果用語「{m.group(0)}」",
                          "相關、組間差異或特徵重要性都不能證明因果；沒有實驗設計時，「導致」「造成」會誤導讀者。",
                          "改寫成「與…有關」「…的組別平均較高」，並在限制中說明可能的干擾因子。",
                          "重新掃描後不再出現。", {"kind": kind, "id": ident}, {"phrase": m.group(0)}))
    for e in items:
        src = s.get(MODELS[e.source_type], e.source_id)
        if src is None:
            out.append(_f(f"REPRO_SOURCE_DELETED:{e.id}", "REPRO_SOURCE_DELETED", "reproducibility", "warning",
                          f"證據「{e.title}」的來源已被刪除", "只剩下快照，讀者無法回到原始結果重現。",
                          "重新產生來源結果並替換這個證據，或在報告中註明。", "證據的來源狀態恢復為可用。",
                          {"kind": "evidence", "id": e.id, "dataset_version_id": e.dataset_version_id}))
        elif e.dataset_version_id and c.active_version_id and e.dataset_version_id != c.active_version_id:
            out.append(_f(f"REPRO_EVIDENCE_OLD_VERSION:{e.id}", "REPRO_EVIDENCE_OLD_VERSION", "reproducibility", "info",
                          f"證據「{e.title}」來自舊的資料版本", "之後的清理可能改變這個結果。",
                          "在目前版本重跑並更新證據，或在解讀中說明版本差異。", "證據標示為目前版本。",
                          {"kind": "evidence", "id": e.id, "dataset_version_id": e.dataset_version_id}))
    return out


# ---------------------------------------------------------------- scan / list / update
def scan_case(case_id: str) -> dict[str, Any]:
    with session_scope() as s:
        c = get_scoped(s, Case, case_id, "Case")
        if not c.dataset_id or not c.active_version_id:
            raise AppError("DATASET_REQUIRED", "這個案件還沒有連結資料集。")
        v = s.get(DatasetVersion, c.active_version_id)
        ds = s.get(Dataset, c.dataset_id)
        if v is None or ds is None:
            raise AppError("DATASET_REQUIRED", "案件的資料版本已不存在。")
        version_ids = list(s.scalars(select(DatasetVersion.id).where(DatasetVersion.dataset_id == c.dataset_id)).all())
        df = files.read_version(v.id)
        found = _data_quality(df, v) + _leakage_and_target(df, v, c.target_column)
        found += _statistics(s, version_ids, v.id) + _experiments(s, c.dataset_id, v.id, df) + _wording_and_sources(s, c)
        if ds.active_version_id != v.id:
            found.append(_f("REPRO_CASE_VERSION_DRIFT", "REPRO_CASE_VERSION_DRIFT", "reproducibility", "info",
                            f"案件使用 v{v.version_number}，資料集目前使用中的是另一個版本",
                            "在其他頁面看到的結果可能來自不同版本。", "在案件首頁選「改用資料集目前版本」，或保留並說明原因。",
                            "案件版本與資料集使用中版本一致。", {"kind": "case", "id": c.id, "dataset_version_id": v.id}))
        now = utcnow()
        existing = {r.fingerprint: r for r in s.scalars(select(RiskFinding).where(RiskFinding.case_id == case_id)).all()}
        seen: set[str] = set()
        new, reopened = 0, 0
        for f in found:
            if f["fingerprint"] in seen:
                continue
            seen.add(f["fingerprint"])
            r = existing.get(f["fingerprint"])
            if r is None:
                s.add(RiskFinding(id=new_id("rf"), case_id=case_id, status="open", first_seen_at=now, last_seen_at=now, updated_at=now, **f))
                new += 1
                continue
            for k in ("check_code", "dimension", "severity", "title", "why", "recommendation", "revalidate", "scope", "evidence", "auto_fix"):
                setattr(r, k, f[k])
            r.last_seen_at = now
            if r.status == "resolved":
                r.status, r.resolved_by, r.resolution, r.updated_at = "open", None, None, now
                reopened += 1
        resolved = 0
        for fp, r in existing.items():
            if fp not in seen and r.status == "open":
                r.status, r.resolved_by, r.updated_at = "resolved", "rescan", now
                r.resolution = {"at": now.isoformat(), "note": "重新掃描後已不存在"}
                resolved += 1
        c.last_scan_at, c.updated_at = now, now
    out = list_risks(case_id)
    out["scan"] = {"new": new, "reopened": reopened, "resolved": resolved, "checked_version_id": v.id, "at": now.isoformat()}
    return out


def risk_dict(r: RiskFinding) -> dict[str, Any]:
    return {"id": r.id, "case_id": r.case_id, "check_code": r.check_code, "dimension": r.dimension,
            "dimension_label": DIMENSIONS.get(r.dimension, r.dimension), "severity": r.severity, "title": r.title, "scope": r.scope,
            "evidence": r.evidence, "why": r.why, "recommendation": r.recommendation, "auto_fix": r.auto_fix,
            "auto_fixable": bool(r.auto_fix), "revalidate": r.revalidate, "status": r.status, "resolved_by": r.resolved_by,
            "resolution": r.resolution, "first_seen_at": r.first_seen_at.isoformat(), "last_seen_at": r.last_seen_at.isoformat()}


def list_risks(case_id: str, status: str | None = None) -> dict[str, Any]:
    with session_scope() as s:
        c = get_scoped(s, Case, case_id, "Case")
        q = select(RiskFinding).where(RiskFinding.case_id == case_id)
        if status:
            q = q.where(RiskFinding.status == status)
        rows = sorted(s.scalars(q).all(), key=lambda r: (r.status != "open", SEVERITY_ORDER.get(r.severity, 9), r.dimension, r.title))
        items = [risk_dict(r) for r in rows]
        last = c.last_scan_at.isoformat() if c.last_scan_at else None
    summary: dict[str, Any] = {"open": {k: 0 for k in SEVERITY_ORDER}, "by_dimension": {}}
    for r in items:
        if r["status"] == "open":
            summary["open"][r["severity"]] = summary["open"].get(r["severity"], 0) + 1
            d = summary["by_dimension"].setdefault(r["dimension"], {"label": r["dimension_label"], "open": 0})
            d["open"] += 1
    for k, label in DIMENSIONS.items():
        summary["by_dimension"].setdefault(k, {"label": label, "open": 0})
    return {"case_id": case_id, "last_scan_at": last, "summary": summary, "items": items,
            "note": "這裡列的是流程與風險指標，不是結果正確率；沒有發現問題也不代表結論一定正確。"}


def update_risk(risk_id: str, action: str, note: str = "", resolution: dict[str, Any] | None = None) -> dict[str, Any]:
    if action not in ("dismiss", "reopen", "resolve"):
        raise AppError("INVALID_ACTION", "action must be dismiss, reopen or resolve")
    with session_scope() as s:
        r = get_scoped(s, RiskFinding, risk_id, "RiskFinding")
        if action == "dismiss":
            if not note.strip():
                raise AppError("REASON_REQUIRED", "請寫下為什麼這個問題可以忽略（會出現在報告的限制中）。")
            if r.severity in ("error", "blocked") and r.dimension == "leakage":
                raise AppError("CANNOT_DISMISS", "資料洩漏錯誤不能忽略；請不要使用該欄位，或重新掃描確認已解決。", status_code=409)
            r.status, r.resolved_by = "dismissed", current_user_id()
            r.resolution = {"at": utcnow().isoformat(), "note": note.strip()[:1000], "action": "dismissed"}
        elif action == "resolve":
            r.status, r.resolved_by = "resolved", current_user_id()
            r.resolution = {"at": utcnow().isoformat(), "note": note.strip()[:1000], **(resolution or {}), "action": "resolved_manually"}
        else:
            r.status, r.resolved_by, r.resolution = "open", None, None
        r.updated_at = utcnow()
        return risk_dict(r)
