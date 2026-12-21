"""AGENT_SPEC §17.1 — routing, reviewer, Traditional Chinese, knowledge base, Python lint, ML diagnostics (no LLM)."""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.agents.reviewer import _numbers, _pool, ungrounded
from app.agents.supervisor import route_rules
from app.agents.zh import to_traditional
from app.knowledge import capabilities as cap
from app.knowledge import search as kb
from app.ml.diagnostics import diagnose, leakage_suspects, target_sentinels
from app.sandbox.lint import lint

ROUTES = [
    ("你可以做哪些事情？", None, "guide"), ("你好", None, "guide"), ("這個平台怎麼用", None, "guide"), ("有哪些功能", None, "guide"),
    ("Welch 和 Student t 檢定差在哪", None, "guide"), ("SHAP 值是什麼意思", None, "guide"), ("什麼是資料洩漏", None, "guide"),
    ("RMSE 怎麼解讀", None, "guide"), ("為什麼要封存測試集", None, "guide"),
    ("不同行政區的平均租金有差異嗎", None, "stats"), ("有電梯的租金比較高嗎？要做檢定", None, "stats"), ("坪數和租金有相關嗎", None, "stats"),
    ("幫我做卡方檢定 district 和 pet_allowed", None, "stats"), ("這個結果的效果量怎麼看", "/statistics", "stats"),
    ("select district, count(*) from data group by 1", None, "sql"), ("幫我寫一個 SQL 算每區平均租金", None, "sql"),
    ("這段查詢為什麼錯", "/sql", "sql"), ("各區有多少物件", None, "sql"), ("租金最高的前幾名", None, "sql"),
    ("幫我用 pandas 算每區的中位數", None, "python"), ("這段程式為什麼報錯", "/python", "python"), ("寫程式畫租金的直方圖", None, "python"),
    ("我的模型為什麼不準", None, "ml"), ("怎麼優化這個模型", None, "ml"), ("是不是過擬合了", None, "ml"), ("要怎麼調參", None, "ml"),
    ("為什麼分數這麼低", "/ml", "ml"), ("模型表現跟 baseline 比怎樣", None, "ml"),
    ("幫我分析這份資料", None, "analyst"), ("清理缺失值", None, "analyst"), ("用 Random Forest 預測 Churn", None, "analyst"),
    ("換成 Logistic Regression，其他條件一樣", None, "analyst"), ("比較剛剛兩次", None, "analyst"), ("幫我想幾個新特徵來預測 Churn", None, "analyst"),
    ("建立特徵集", None, "analyst"), ("套用", None, "analyst"),
]


def test_rule_router_accuracy() -> None:
    wrong = [(m, exp, route_rules(m, p)[0]) for m, p, exp in ROUTES if route_rules(m, p)[0] != exp]
    assert len(wrong) / len(ROUTES) <= 0.1, wrong  # spec: rule mode ≥ 75 %, we hold the labelled set to ≥ 90 %
    assert not wrong, wrong


def test_reviewer_number_check() -> None:
    pool = _pool([{"p_value": 0.0031, "rows": 1534, "mean": 23456.789}])
    assert ungrounded("p = 0.0031，共 1,534 列，平均 23,457 元", pool, set()) == []
    assert ungrounded("準確率 0.987，平均 23,457 元", pool, set()) == ["0.987"]
    assert ungrounded("2024 年、第 3 點、0.31%", pool, set()) == []  # year, list number; 0.31 % == 0.0031
    assert ungrounded("你說的 9999999", pool, {9999999.0}) == []  # numbers the user wrote are exempt
    assert [v for _, v in _numbers("```sql\nlimit 50\n```\n結果 12.5")] == [12.5]  # code is ignored


def test_traditional_chinese_keeps_code() -> None:
    out = to_traditional("数字与事实。`软件_col` 和 ```python\nprint('信息')\n``` 软件信息。")
    assert out.startswith("數字與事實") and "`软件_col`" in out and "print('信息')" in out and out.endswith("軟體資訊。")
    already = "平台文件、分布、台北都已經是繁體，資料共 1,534 列。"
    assert to_traditional(already) == already  # Traditional text is never rewritten (台北 must not become 臺北)
    assert to_traditional("置信区间与样本量") == "信賴區間與樣本數"


def test_knowledge_search_and_consistency() -> None:
    for q, doc in [("Welch 和 Student t 差在哪", "stats/"), ("SHAP 值是什麼意思", "ml/shap.md"), ("坪和平方公尺怎麼統一", "data/dq-numbers-with-units.md"),
                   ("怎麼邀請成員", "pages/settings.md"), ("為什麼要封存測試集", "ml/sealed-test-set.md"), ("過擬合怎麼辦", "ml/overfitting.md")]:
        assert any(h["doc"].startswith(doc) for h in kb.search(q, 3)), q
    # every page a document points to exists, and the page table mirrors the frontend router
    router = (Path(__file__).resolve().parents[3] / "frontend/src/router/index.ts").read_text(encoding="utf-8")
    router_paths = set(re.findall(r"path: '(/[a-z]*)'", router))
    assert {p["path"] for p in cap.PAGES} <= router_paths
    for f in kb.DOCS.rglob("*.md"):
        meta, _ = kb._front(f.read_text(encoding="utf-8"))
        if meta.get("page"):
            assert meta["page"] in cap.PATHS, f"{f.name}: unknown page {meta['page']}"
    assert kb.stats()["documents"] >= 80


def test_capabilities_are_generated() -> None:
    c = cap.capabilities()
    agents = {a["agent"]: a for a in c["assistant"]}
    assert set(agents) == {"guide", "analyst", "stats", "sql", "python", "ml"}
    assert "search_docs" in agents["guide"]["tools"] and "diagnose_experiment" in agents["ml"]["tools"]


@pytest.mark.parametrize("code,bad", [
    ("import os\nos.system('ls')", "IMPORT_NOT_ALLOWED"), ("open('x.txt','w')", "CALL_NOT_ALLOWED"), ("df.to_csv('a.csv')", "IO_NOT_ALLOWED"),
    ("eval('1+1')", "CALL_NOT_ALLOWED"), ("df.__class__", "DUNDER"), ("import requests", "IMPORT_NOT_ALLOWED"), ("x = (", "SYNTAX_ERROR"),
    ("import subprocess", "IMPORT_NOT_ALLOWED"), ("pd.read_csv('/etc/passwd')", "IO_NOT_ALLOWED"), ("getattr(df, 'x')", "CALL_NOT_ALLOWED"),
    ("__import__('os')", "CALL_NOT_ALLOWED"), ("from socket import socket", "IMPORT_NOT_ALLOWED"),
])
def test_python_lint_blocks(code: str, bad: str) -> None:
    assert bad in {p["code"] for p in lint(code)}


def test_python_lint_allows_normal_code() -> None:
    assert lint("import numpy as np\nfrom scipy import stats\nprint(df.groupby('a')['b'].mean())\nsave_dataframe(df.dropna(), 'x')") == []


def _rent_df(n: int = 400) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    area = rng.uniform(8, 40, n)
    rent = np.round(area * 900 + rng.normal(0, 2000, n))
    rent[:8] = 9_999_999  # sentinel for "unknown"
    return pd.DataFrame({"area": area, "rooms": rng.integers(1, 4, n), "monthly_rent": rent, "rent_per_ping": rent / area,
                         "district": rng.choice([f"d{i}" for i in range(80)], n)})


def _exp(df: pd.DataFrame, **metrics) -> dict:  # type: ignore[no-untyped-def]
    return {"id": "e1", "name": "trial", "task_type": "regression", "status": "completed",
            "config": {"target": "monthly_rent", "features": ["area", "rooms", "rent_per_ping", "district"], "params": {}, "primary_metric": "rmse"},
            "metrics": {"validation": {"rmse": 788_850.0, "r2": -0.0001}, "train": {"rmse": 795_085.0, "r2": 0.0048},
                        "baseline": {"rmse": 694_201.0}, "validation_std": {"rmse": 134_554.0}, **metrics}, "repro": {}}


def test_diagnosis_taipei_like_case_in_order() -> None:
    df = _rent_df()
    codes = [f["code"] for f in diagnose(_exp(df), df)]
    assert codes[:3] == ["TARGET_SENTINEL", "LEAKAGE_SUSPECT", "NO_BETTER_THAN_BASELINE"]
    assert "HIGH_CARDINALITY" in codes and "SKEWED_TARGET" in codes
    leak = next(f for f in diagnose(_exp(df), df) if f["code"] == "LEAKAGE_SUSPECT")
    assert leak["actions"][0]["tool"] == "clone_experiment" and leak["actions"][0]["args"]["drop_features"] == ["rent_per_ping"]


def test_diagnosis_rules_have_counter_examples() -> None:
    rng = np.random.default_rng(1)
    clean = pd.DataFrame({"area": rng.uniform(8, 40, 300), "rooms": rng.integers(1, 4, 300)})
    clean["monthly_rent"] = clean["area"] * 900 + rng.normal(0, 3000, 300)
    assert target_sentinels(clean["monthly_rent"]) is None
    assert leakage_suspects(clean, ["area", "rooms"], "monthly_rent", None) == []
    strong = clean.assign(monthly_rent=clean["area"] * 900 + rng.normal(0, 100, 300))  # a genuinely strong predictor
    f = next(x for x in diagnose({**_exp(strong), "config": {**_exp(strong)["config"], "features": ["area", "rooms"]}}, strong) if x["code"] == "LEAKAGE_SUSPECT")
    assert f["severity"] == "warning"  # correlation alone is "please verify", not an error
    good = {"id": "e2", "name": "ok", "task_type": "regression", "status": "completed",
            "config": {"target": "monthly_rent", "features": ["area", "rooms"], "params": {"n_estimators": 200}, "primary_metric": "rmse"},
            "metrics": {"validation": {"rmse": 520.0, "r2": 0.97}, "train": {"rmse": 480.0, "r2": 0.975}, "baseline": {"rmse": 8000.0},
                        "validation_std": {"rmse": 20.0}}, "repro": {}}
    assert diagnose(good, clean) == []
    over = {**good, "metrics": {**good["metrics"], "train": {"r2": 0.99, "rmse": 50.0}, "validation": {"r2": 0.70, "rmse": 3000.0}}}
    assert [f["code"] for f in diagnose(over, clean)] == ["OVERFITTING"]
    clf = {"id": "e3", "name": "c", "task_type": "classification", "status": "completed",
           "config": {"target": "y", "features": ["a"], "params": {"C": 1}, "primary_metric": "accuracy"},
           "metrics": {"validation": {"f1_macro": 0.62, "accuracy": 0.93}, "train": {"f1_macro": 0.64}, "baseline": {"f1_macro": 0.48}}, "repro": {}}
    cdf = pd.DataFrame({"a": rng.normal(size=300), "y": ["no"] * 280 + ["yes"] * 20})
    assert "CLASS_IMBALANCE" in [f["code"] for f in diagnose(clf, cdf)]
