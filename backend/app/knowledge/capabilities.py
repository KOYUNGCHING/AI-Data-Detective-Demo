"""What the platform and the assistant can do — generated, not hand-written (AGENT_SPEC §10.3).

PAGES mirrors frontend/src/router/index.ts (a test keeps the two in sync). The assistant part is built from the
specialist roster and the tool registry, so it cannot drift from the code.
"""
from __future__ import annotations

from typing import Any

PAGES: list[dict[str, Any]] = [
    {"path": "/", "title": "總覽", "can": ["看目前資料集與案件的狀態", "從範例案件開始"]},
    {"path": "/cases", "title": "案件", "can": ["建立調查案件（問題、目標欄位、假設、成功條件）", "一鍵開啟範例案件"]},
    {"path": "/tutorial", "title": "教學關卡", "can": ["一步一步的互動教學（7 關）"]},
    {"path": "/data", "title": "資料集", "can": ["上傳 CSV／Excel／JSON／Parquet", "查看與切換資料版本", "下載任一版本"]},
    {"path": "/profile", "title": "Profiling 與品質", "can": ["欄位型態、缺值、唯一值、分佈", "資料品質問題清單"]},
    {"path": "/cleaning", "title": "Cleaning Studio", "can": ["11 種清理操作（補值、去重、型別轉換、抽取數字換算單位…）", "先預覽再套用，每次套用產生新版本"]},
    {"path": "/eda", "title": "Auto EDA", "can": ["自動分佈、相關、趨勢圖", "把圖加入證據"]},
    {"path": "/statistics", "title": "統計檢定", "can": ["22 種檢定與方法選擇器", "假設檢查、事後比較、多重比較校正、效果量、診斷圖"]},
    {"path": "/sql", "title": "SQL Editor", "can": ["唯讀 SQL 查詢（DuckDB）", "查詢歷史"]},
    {"path": "/python", "title": "Python Editor", "can": ["在沙箱執行 pandas／plotly 程式", "把結果存成新資料版本"]},
    {"path": "/features", "title": "特徵工程", "can": ["19 種特徵轉換", "自動建議、洩漏檢查、建立特徵集"]},
    {"path": "/ml", "title": "機器學習", "can": ["21 個模型的分類、迴歸、分群、異常偵測", "AutoML 超參數搜尋（封存測試集）", "SHAP 模型解釋", "比較實驗"]},
    {"path": "/evidence", "title": "證據板", "can": ["整理證據、寫解讀與限制", "回到產生證據的來源"]},
    {"path": "/risks", "title": "風險中心", "can": ["掃描資料品質、統計、洩漏、模型等六個面向的風險", "預覽並套用建議修正"]},
    {"path": "/reports", "title": "報告", "can": ["從案件產生報告", "匯出 HTML、列印成 PDF"]},
    {"path": "/dashboard", "title": "Dashboard", "can": ["拖拉排版 6 種元件", "篩選、發布版本、匯出 HTML"]},
    {"path": "/workflows", "title": "流程", "can": ["把清理與分析步驟記成流程", "換一份新資料一鍵重跑"]},
    {"path": "/settings", "title": "成員與紀錄", "can": ["成員與角色、邀請連結", "操作紀錄"]},
]
PATHS = {p["path"]: p for p in PAGES}


def assistant_capabilities() -> list[dict[str, Any]]:
    from ..agents.state import AGENTS
    from ..agents.tools.registry import tools_for

    return [{"agent": k, "name": v["name"], "role": v["role"], "tools": tools_for(k)} for k, v in AGENTS.items()]


def capabilities() -> dict[str, Any]:
    return {"pages": PAGES, "assistant": assistant_capabilities()}


def page_link(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    p = PATHS.get(path)
    if not p:
        raise KeyError(path)
    q = "&".join(f"{k}={v}" for k, v in (params or {}).items())
    return {"path": path + (f"?{q}" if q else ""), "title": p["title"]}
