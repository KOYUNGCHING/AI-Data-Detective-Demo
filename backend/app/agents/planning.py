"""Plan validation and the rule-based fallback planner.

The LLM proposes; this module disposes. Every LLM plan is checked against the tool contracts and
the dataset schema. When there is no model, or the model's plan is still invalid after one repair,
the rule-based planner below produces a conservative plan so the agent always does something sensible.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..core.errors import AppError
from ..ml.model_registry import REGISTRY as MODELS
from .tools.registry import REGISTRY as TOOLS

PSEUDO_TOOLS = {"query_data"}  # handled by the SQL subagent
ALL_TOOL_NAMES = [*(n for n, t in TOOLS.items() if "analyst" in t.agents), *PSEUDO_TOOLS]  # the analyst planner only
MAX_STEPS = 5

INTENT_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    # specific phrases only: "特徵重要性 / feature importance" is an ML question, not feature engineering
    ("features", ("特徵工程", "特徵集", "候選特徵", "新特徵", "幾個特徵", "建立特徵", "建議特徵", "特徵建議", "衍生變數", "衍生欄位",
                  "feature engineering", "feature set", "new feature", "suggest feature", "engineer")),
    ("compare", ("比較", "compare", "哪個比較好", "哪一個好", "差別")),
    ("ml", ("訓練", "預測", "模型", "train", "predict", "model", "分類", "迴歸", "回歸", "分群", "cluster", "異常", "anomal",
            "random forest", "xgboost", "logistic", "隨機森林", "換成", "其他條件一樣")),
    ("cleaning", ("清理", "清洗", "缺失", "補值", "重複", "離群", "clean", "missing", "duplicate", "outlier", "impute")),
    ("statistics", ("檢定", "顯著", "相關", "t-test", "ttest", "anova", "卡方", "chi", "p值", "p-value", "correlat", "significan")),
    ("sql", ("sql", "select ", "查詢", "多少", "平均", "總和", "總共", "排名", "前幾", "最多", "最少", "top", "count", "average",
             "sum", "group by", "每個", "各個", "分組")),
    ("analysis", ("分析", "概覽", "看看", "探索", "eda", "overview", "analy", "explore", "describe", "summary", "摘要", "品質", "quality")),
]
GREETINGS = ("你好", "哈囉", "嗨", "hello", "hi", "hey", "謝謝", "thank", "你是誰", "你能做什麼", "你會什麼", "help", "怎麼用")

MODEL_KEYWORDS: list[tuple[tuple[str, ...], dict[str, str]]] = [
    (("random forest", "隨機森林", "randomforest", "rf"), {"classification": "random_forest_clf", "regression": "random_forest_reg"}),
    (("xgboost", "xgb"), {"classification": "xgboost_clf", "regression": "xgboost_reg"}),
    (("logistic", "邏輯", "羅吉斯"), {"classification": "logistic_regression"}),
    (("decision tree", "決策樹"), {"classification": "decision_tree_clf"}),
    (("svm", "支持向量"), {"classification": "svm_clf"}),
    (("knn", "近鄰"), {"classification": "knn_clf"}),
    (("gradient boosting", "梯度提升", "hgb", "histgradient"), {"classification": "gradient_boosting_clf", "regression": "gradient_boosting_reg"}),
    (("linear regression", "線性迴歸", "線性回歸"), {"regression": "linear_regression"}),
    (("ridge",), {"regression": "ridge"}),
    (("lasso",), {"regression": "lasso"}),
    (("kmeans", "k-means", "k means"), {"clustering": "kmeans"}),
    (("dbscan",), {"clustering": "dbscan"}),
    (("isolation forest", "孤立森林"), {"anomaly_detection": "isolation_forest"}),
]


@dataclass
class Context:
    """What the planner knows about the workspace and conversation (lightweight references only)."""

    columns: list[dict[str, Any]]  # [{name, dtype, semantic_type}]
    row_count: int
    task: dict[str, Any] = field(default_factory=dict)  # {"type", "target"}
    experiment_ids: list[str] = field(default_factory=list)
    last_sql: str | None = None

    @property
    def names(self) -> list[str]:
        return [c["name"] for c in self.columns]

    def col(self, name: str) -> dict[str, Any] | None:
        return next((c for c in self.columns if c["name"] == name), None)


# "租金比較高嗎" compares two groups of data (a test), not two experiments (evaluation round 2, Q4)
COMPARATIVE = re.compile(r"比較(高|低|貴|便宜|多|少|大|小|長|短|快|慢|好賣|容易)|會不會(比較)?(高|低|貴)|有沒有比較")
SWITCH_MODEL = ("換成", "改用", "換用", "switch to", "其他條件一樣", "條件不變", "再跑一次")


def intent_hint(message: str) -> str:
    m = message.lower().strip()
    if re.match(r"^\s*(select|with)\b", m):
        return "sql"
    if len(m) <= 20 and any(g in m for g in GREETINGS):
        return "chat"
    if any(w in m for w in SWITCH_MODEL) and any(k in m for ks, _ in MODEL_KEYWORDS for k in ks if len(k) > 2):
        return "ml"  # "換成 Ridge 再跑一次，跟剛剛比較" — train first, then compare (evaluation round 2, Q8)
    if COMPARATIVE.search(m):
        return "statistics"
    for intent, words in INTENT_KEYWORDS:
        if any(w in m for w in words):
            return intent
    return "chat" if any(g in m for g in GREETINGS) else "analysis"


# Chinese words people use for common English column-name tokens ("各行政區的租金" → district, monthly_rent).
ZH_TOKENS: dict[str, tuple[str, ...]] = {
    "行政區": ("district",), "區域": ("district", "region", "area_name"), "地區": ("region", "district", "city"), "城市": ("city",),
    "租金": ("rent",), "房租": ("rent",), "價格": ("price",), "價錢": ("price",), "房價": ("price",), "坪數": ("area", "ping", "size"),
    "面積": ("area", "size"), "房型": ("room_type", "type"), "房間數": ("rooms",), "房間": ("rooms",), "電梯": ("elevator",), "樓層": ("floor",),
    "總樓層": ("total_floors",), "屋齡": ("age",), "寵物": ("pet",), "捷運": ("mrt",), "家具": ("furnished",), "傢俱": ("furnished",),
    "刊登日期": ("listed_date", "date"), "日期": ("date",), "性別": ("gender", "sex"), "年齡": ("age",), "收入": ("income",), "薪資": ("salary",),
    "薪水": ("salary",), "流失": ("churn",), "月費": ("monthly_charges", "charges"), "費用": ("charges", "cost"), "年資": ("tenure",),
    "合約": ("contract",), "銷售額": ("sales", "revenue"), "營收": ("revenue",), "數量": ("quantity", "qty"), "類別": ("category",), "分數": ("score",),
}


def _zh_hits(m: str, names: list[str]) -> list[tuple[int, str]]:
    """(position in message, column) for Chinese words that map to a column. A word maps to the best column only:
    the token as the head (last part) beats the token elsewhere; fewer parts beat more (monthly_rent over rent_per_ping)."""
    hits: list[tuple[int, str]] = []
    for zh, toks in sorted(ZH_TOKENS.items(), key=lambda kv: -len(kv[0])):
        pos = m.find(zh)
        if pos < 0:
            continue
        cands = []
        for n in names:
            low = n.lower()
            parts = [p for p in re.split(r"[_\s]+", low) if p]
            for rank, t in enumerate(toks):
                if low == t:
                    cands.append((0, 0, rank, len(parts), n))
                elif t in parts:
                    cands.append((1, 0 if parts[-1] == t else 1, rank, len(parts), n))
        if cands:
            hits.append((pos, min(cands)[-1]))
    return hits


def mentioned_columns(message: str, names: list[str]) -> list[str]:
    m = message.lower()
    found = []
    for n in sorted(names, key=len, reverse=True):
        variants = {n.lower(), n.lower().replace("_", " ")}
        if any(v in m for v in variants if len(v) >= 2) and not any(n.lower() in f.lower() for f in found):
            found.append(n)
    pos = {n: (m.find(n.lower()) if n.lower() in m else m.find(n.lower().replace("_", " "))) for n in found}
    if len(found) < 2:  # only fall back to Chinese words when the message does not name the columns itself
        for p, n in _zh_hits(m, names):
            if n not in pos:
                pos[n] = p
    return sorted(pos, key=lambda n: pos[n])


def target_from_message(message: str, cols: list[str]) -> str | None:
    """Prefer the column named right after 預測/predict ('用 A 和 B 預測 Churn' → Churn)."""
    m = message.lower()
    anchors = [i for i in (m.find("預測"), m.find("predict"), m.find("target"), m.find("目標")) if i >= 0]
    if anchors and cols:
        a = min(anchors)
        after = [(m.find(c.lower(), a), c) for c in cols if m.find(c.lower(), a) >= 0]
        if after:
            return min(after)[1]
    return cols[0] if cols else None


def infer_task(ctx: Context, target: str) -> str:
    c = ctx.col(target) or {}
    sem = c.get("semantic_type")
    if sem == "numeric" and c.get("unique", 100) > 15:
        return "regression"
    return "classification"


def model_for(message: str, task: str) -> str | None:
    m = message.lower()
    for words, mapping in MODEL_KEYWORDS:
        if any(re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", m) if w.isascii() else w in m for w in words):
            return mapping.get(task) or next(iter(mapping.values()))
    return None


DEFAULT_MODEL = {"classification": "random_forest_clf", "regression": "random_forest_reg", "clustering": "kmeans", "anomaly_detection": "isolation_forest"}


def rule_plan(message: str, ctx: Context, hint: str | None = None) -> dict[str, Any]:
    """Conservative plan without a language model."""
    intent = hint or intent_hint(message)
    m = message.lower()
    cols = mentioned_columns(message, ctx.names)
    steps: list[dict[str, Any]] = []
    clarification = None

    def step(tool: str, args: dict[str, Any], purpose: str) -> None:
        steps.append({"tool": tool, "args": args, "purpose": purpose})

    if intent == "features":
        train_words = ("訓練", "train", "fit", "建模", "跑模型")
        if any(w in m for w in train_words):  # "用剛剛的特徵集訓練 ..." → an ML plan that uses the latest feature set
            sub = rule_plan(message, ctx, hint="ml")
            for st in sub["steps"]:
                if st["tool"] in ("train_model",):
                    st["args"]["feature_set_id"] = "last"
            return {**sub, "intent": "ml" if sub["steps"] else sub["intent"]}
        target = target_from_message(message, cols) if cols else ctx.task.get("target")
        create = any(w in m for w in ("建立", "產生", "套用", "存", "登錄", "create", "build", "make", "save", "apply"))
        if create:
            step("create_feature_set", {"name": "agent_features", "use_suggestions": 5, **({"target": target} if target else {})},
                 "建立建議的特徵集（需要你核准）")
        else:
            step("suggest_features", {**({"target": target} if target else {}), "max_n": 6}, "根據欄位型態與目標提出候選特徵")
    elif intent == "chat":
        pass
    elif intent == "sql":
        if re.match(r"^\s*(select|with)\b", m):
            step("execute_sql", {"query": message.strip().rstrip(";")}, "執行使用者提供的 SQL")
        else:
            step("query_data", {"question": message}, "用 SQL 回答資料問題")
    elif intent == "analysis":
        step("inspect_dataset", {}, "檢查欄位、型別與資料品質")
        step("run_eda", {"target": ctx.task.get("target"), "max_charts": 8}, "產生分布、相關與趨勢圖")
    elif intent == "statistics":
        nums = [c for c in cols if (ctx.col(c) or {}).get("semantic_type") == "numeric"]
        cats = [c for c in cols if (ctx.col(c) or {}).get("semantic_type") in ("categorical", "boolean")]
        if len(nums) >= 2:
            step("run_statistical_test", {"test": "spearman" if "spearman" in m else "pearson", "params": {"x": nums[0], "y": nums[1]}}, "檢定兩個數值欄位的相關")
        elif nums and cats:
            levels = (ctx.col(cats[0]) or {}).get("unique", 3)
            test = "welch" if levels == 2 else "anova"
            step("run_statistical_test", {"test": test, "params": {"value_column": nums[0], "group_column": cats[0]}}, "比較各組的平均數")
        elif len(cats) >= 2:
            step("run_statistical_test", {"test": "chi_square", "params": {"x": cats[0], "y": cats[1]}}, "檢定兩個類別欄位是否相關")
        else:
            clarification = "要檢定哪兩個欄位？請直接寫出欄位名稱，例如「Tenure_Months 和 Monthly_Charges 有關嗎」。"
    elif intent == "cleaning":
        apply = any(w in m for w in ("套用", "執行", "幫我刪", "幫我移除", "幫我補", "刪掉", "刪除", "移除", "apply", "remove", "drop", "直接"))
        if "重複" in m or "duplicate" in m:
            method, params = "drop_duplicates", {}
        elif any(w in m for w in ("缺失", "補值", "missing", "impute")):
            targets = [c for c in (cols or ctx.names) if (ctx.col(c) or {}).get("semantic_type") == "numeric" and (ctx.col(c) or {}).get("null_rate", 0) > 0]
            method, params = "fill_missing", {"columns": targets or cols[:1], "strategy": "median"}
            if not params["columns"]:
                clarification = "要補哪些欄位的缺失值？"
        elif any(w in m for w in ("離群", "outlier")) and cols:
            method, params = "flag_outliers", {"column": cols[0], "method": "iqr"}
        else:
            method, params = "", {}
            step("inspect_dataset", {}, "找出需要清理的品質問題")
        if method and not clarification:
            step("apply_cleaning" if apply else "preview_cleaning", {"method": method, "params": params}, "清理資料" if apply else "預覽清理影響")
    elif intent == "compare":
        if len(ctx.experiment_ids) >= 2:
            ids = ctx.experiment_ids[-2:] if not any(w in m for w in ("全部", "所有", "all")) else ctx.experiment_ids[-10:]
            step("compare_experiments", {"experiment_ids": ids}, "比較實驗結果")
        else:
            clarification = "目前這段對話裡少於兩個實驗，要先訓練哪些模型來比較？"
    elif intent == "ml":
        same = any(w in m for w in ("其他條件一樣", "條件不變", "一樣的設定", "same setting", "same as before", "換成", "改用", "switch to"))
        task = ctx.task.get("type") or "classification"
        if same and ctx.experiment_ids:
            mid = model_for(message, task)
            if mid:
                step("clone_experiment", {"experiment_id": "last", "model_id": mid}, "沿用上一個實驗的設定換模型")
                if any(w in m for w in ("比較", "compare", "差多少", "哪個好")):
                    step("compare_experiments", {"experiment_ids": ["previous", "last"]}, "跟上一個實驗比較")
            else:
                clarification = "要換成哪一個模型？例如 Random Forest、Logistic Regression、Gradient Boosting。"
        else:
            unsupervised = "clustering" if any(w in m for w in ("分群", "cluster")) else "anomaly_detection" if any(w in m for w in ("異常", "anomal")) else None
            if unsupervised:
                step("train_model", {"task_type": unsupervised, "model_id": model_for(message, unsupervised) or DEFAULT_MODEL[unsupervised],
                                     "features": [c for c in cols] or None}, "非監督式模型")
            else:
                target = target_from_message(message, cols) or ctx.task.get("target")
                if not target:
                    clarification = "要預測哪一個欄位（目標欄位）？"
                else:
                    task = infer_task(ctx, target)
                    model_id = model_for(message, task) or DEFAULT_MODEL[task]
                    if any(w in m for w in ("訓練", "train", "跑", "fit", "建模", "用 ", "用")) or model_for(message, task):
                        feats = [c for c in cols if c != target]
                        args = {"task_type": task, "target": target, "model_id": model_id, **({"features": feats} if feats else {})}
                        step("train_model", args, f"訓練模型預測 {target}")
                    else:
                        step("run_eda", {"target": target, "max_charts": 8}, f"先了解各欄位與 {target} 的關係")
    return {"intent": "clarify" if clarification and not steps else intent, "goal": message[:200],
            "clarification": clarification, "steps": steps[:MAX_STEPS], "source": "rules"}


def _fix_column(name: Any, ctx: Context) -> Any:
    if not isinstance(name, str) or name in ctx.names:
        return name
    low = {n.lower(): n for n in ctx.names}
    return low.get(name.lower(), low.get(name.lower().replace(" ", "_"), name))


COLUMN_ARG_KEYS = {"target", "time_column", "group_column", "x", "y", "value_column", "column", "order_by", "group_by"}


def normalize_and_validate(plan: Any, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Return (cleaned plan, errors). Fixes column-name casing; checks tools, args and columns."""
    errors: list[str] = []
    if not isinstance(plan, dict):
        return {"intent": "chat", "steps": []}, ["plan must be a JSON object"]
    steps_in = plan.get("steps") or []
    if not isinstance(steps_in, list):
        errors.append("steps must be a list")
        steps_in = []
    if len(steps_in) > MAX_STEPS:
        errors.append(f"at most {MAX_STEPS} steps")
    steps: list[dict[str, Any]] = []
    for i, s in enumerate(steps_in[:MAX_STEPS], 1):
        if not isinstance(s, dict):
            errors.append(f"step {i} is not an object")
            continue
        name, args = s.get("tool"), s.get("args") or {}
        if not isinstance(args, dict):
            errors.append(f"step {i}: args must be an object")
            continue
        if name not in ALL_TOOL_NAMES:
            errors.append(f"step {i}: unknown tool '{name}'. Use one of {ALL_TOOL_NAMES}")
            continue
        args = _fix_args(args, ctx)
        if name == "query_data":
            if not isinstance(args.get("question"), str) or not args["question"].strip():
                errors.append(f"step {i}: query_data needs a 'question'")
                continue
        else:
            try:
                parsed = TOOLS[name].parse(args)
                args = parsed.model_dump(exclude_none=True)
            except AppError as e:
                errors.append(f"step {i}: {e.message}")
                continue
            errors += [f"step {i}: {msg}" for msg in _semantic_checks(name, args, ctx)]
        steps.append({"tool": name, "args": args, "purpose": str(s.get("purpose") or "")[:200]})
    intent = plan.get("intent") if plan.get("intent") in ("analysis", "sql", "statistics", "cleaning", "features", "ml", "compare", "chat", "clarify") else "chat"
    clar = plan.get("clarification") if isinstance(plan.get("clarification"), str) and plan.get("clarification").strip() else None
    return {"intent": intent, "goal": str(plan.get("goal") or "")[:300], "clarification": clar, "steps": steps}, errors


def _fix_args(args: dict[str, Any], ctx: Context) -> dict[str, Any]:
    out = dict(args)
    for k, v in list(out.items()):
        if k in COLUMN_ARG_KEYS:
            out[k] = [_fix_column(x, ctx) for x in v] if isinstance(v, list) else _fix_column(v, ctx)
        elif k in ("features", "columns") and isinstance(v, list):
            out[k] = [_fix_column(x, ctx) for x in v]
        elif k == "params" and isinstance(v, dict):
            out[k] = _fix_args(v, ctx)
        elif k == "specs" and isinstance(v, list):
            out[k] = [{**sp, "columns": [_fix_column(x, ctx) for x in (sp.get("columns") or [])],
                       "params": _fix_args(sp.get("params") or {}, ctx)} if isinstance(sp, dict) else sp for sp in v]
    return out


def _semantic_checks(name: str, args: dict[str, Any], ctx: Context) -> list[str]:
    errs = []
    cols: list[Any] = []
    for k, v in args.items():
        if k in COLUMN_ARG_KEYS:
            cols += v if isinstance(v, list) else [v]
        elif k in ("features", "columns") and isinstance(v, list):
            cols += v
        elif k == "params" and isinstance(v, dict) and name == "run_statistical_test":
            for kk, vv in v.items():
                if kk in COLUMN_ARG_KEYS:
                    cols += vv if isinstance(vv, list) else [vv]
    bad = [c for c in cols if isinstance(c, str) and c not in ctx.names]
    if bad:
        errs.append(f"unknown column(s) {bad}; available: {ctx.names[:40]}")
    if name in ("train_model",):
        mid, task = args.get("model_id"), args.get("task_type")
        spec = MODELS.get(mid or "")
        if spec is None:
            errs.append(f"unknown model_id '{mid}'; valid for {task}: {[m for m, s in MODELS.items() if s.task_type == task]}")
        elif spec.task_type != task:
            errs.append(f"model '{mid}' is for {spec.task_type}, not {task}")
        if task in ("classification", "regression") and not args.get("target"):
            if ctx.task.get("target"):
                args["target"] = ctx.task["target"]
            else:
                errs.append("supervised training needs a target column")
        if task in ("clustering", "anomaly_detection") and args.get("target"):
            args.pop("target")
    if name == "clone_experiment" and args.get("model_id") and args["model_id"] not in MODELS:
        errs.append(f"unknown model_id '{args['model_id']}'")
    return errs


def resolve_refs(args: dict[str, Any], experiment_ids: list[str]) -> dict[str, Any]:
    """Resolve 'last' / 'previous' experiment references against the conversation's experiments."""
    def one(x: Any) -> Any:
        if x in ("last", "latest") and experiment_ids:
            return experiment_ids[-1]
        if x in ("previous", "prev") and len(experiment_ids) >= 2:
            return experiment_ids[-2]
        return x

    out = dict(args)
    if "experiment_id" in out:
        out["experiment_id"] = one(out["experiment_id"])
    if isinstance(out.get("experiment_ids"), list):
        ids = [one(x) for x in out["experiment_ids"]]
        out["experiment_ids"] = list(dict.fromkeys(ids))
    return out
