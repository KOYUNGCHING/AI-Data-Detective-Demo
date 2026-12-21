"""Traditional-Chinese text for data-quality checks (spec §95 R-07).

profiling.quality_checks() keeps the English `message` (tests, logs, API compatibility) and adds `message_zh` built here
from the same details, so the risk center, the Profile page and reports show one consistent Chinese sentence.
"""
from __future__ import annotations

from typing import Any


def _pct(x: Any) -> str:
    try:
        return f"{float(x):.1%}"
    except (TypeError, ValueError):
        return "?"


def _list(xs: Any, n: int = 4) -> str:
    items = [str(x) for x in (xs or [])][:n]
    return "、".join(items) + ("…" if xs and len(xs) > n else "")


def zh(check: str, message: str, d: dict[str, Any]) -> str:
    try:
        if check == "duplicates":
            return f"有 {d['count']} 列完全重複（{_pct(d.get('rate'))}）"
        if check == "missing":
            return f"缺值 {_pct(d.get('rate'))}（{d.get('count')} 列）"
        if check == "constant":
            return "整欄只有一個值（或全部是空的）"
        if check == "high_cardinality":
            return f"有 {d.get('unique')} 個不同的值"
        if check == "duplicate_ids":
            return f"{d['count']} 列重複使用前面出現過的 ID，內容卻不同（例如 {_list(d.get('ids'), 3)}）"
        if check == "potential_outliers":
            return f"{d['count']} 個值落在 1.5×IQR 之外（只標記，不刪除）"
        if check == "boolean_like":
            sp = d.get("spellings") or []
            return f"是／否有 {len(sp)} 種寫法（{_list(sp, 5)}），建議轉成 boolean"
        if check == "numbers_with_units":
            return f"數字夾帶單位（{_list(d.get('units'))}），先抽取數字並換算成同一單位"
        if check == "invalid_types":
            return f"{_pct(d.get('numeric_rate'))} 是數字，其餘不是（例如缺值記號或文字）"
        if check == "invalid_dates":
            return f"{d['count']} 個值無法解析成日期"
        if check == "mixed_date_formats":
            lay = d.get("layouts") or {}
            return "日期格式混用：" + "、".join(f"{k} × {v}" for k, v in lay.items())
        if check == "ambiguous_dates":
            hint = "其他日期的第一段有大於 12 的數字，這些很可能是「日在前」" if d.get("day_first_evidence") and not d.get("month_first_evidence") \
                else "轉換時請明確指定格式"
            return f"{d.get('ambiguous')} 個日期（例如 05-03-2024）分不出日／月順序，自動解析會當成「月在前」；{hint}"
        if check == "inconsistent_categories":
            ex = d.get("examples") or {}
            first = next(iter(ex.values()), [])
            return f"{len(ex)} 個類別只差在大小寫或空白（例如 {_list(first, 3)}）"
        if check == "possible_aliases":
            ex = d.get("examples") or {}
            first = next(iter(ex.values()), []) if isinstance(ex, dict) else (ex[0] if ex else [])
            return f"{len(ex)} 組看起來是同一類別的不同寫法（例如 {'／'.join(map(str, first[:3]))}），請確認後用對照表合併"
    except (KeyError, TypeError, ValueError):
        pass
    return message


CHECK_LABEL = {
    "duplicates": "重複列", "missing": "缺值", "constant": "常數欄", "high_cardinality": "類別過多", "duplicate_ids": "ID 重複",
    "potential_outliers": "可能的極端值", "boolean_like": "是否值寫法不一", "numbers_with_units": "數字夾帶單位",
    "invalid_types": "型別不一致", "invalid_dates": "無法解析的日期", "mixed_date_formats": "日期格式混用",
    "ambiguous_dates": "日／月順序不明", "inconsistent_categories": "類別大小寫不一", "possible_aliases": "疑似同義類別",
}
