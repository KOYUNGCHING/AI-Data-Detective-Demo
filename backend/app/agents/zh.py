"""Traditional Chinese (Taiwan) output — AGENT_SPEC §6.5 step 4, spec §95 R-02.

Only sentences that contain Simplified-only characters are converted, so text that is already Traditional is never
rewritten (OpenCC alone would turn 台北 into 臺北 and 分布 into 分佈). Converted sentences use OpenCC `s2tw`
(characters) plus a short list of mainland → Taiwan terms. Code blocks, inline code and quoted text are left untouched.
"""
from __future__ import annotations

import os
import re
from functools import lru_cache

_PROTECT = re.compile(r"```.*?```|`[^`\n]+`|「[^」\n]*」|\"[^\"\n]*\"", re.S)
_SENTENCE = re.compile(r"[^。！？；\n]*[。！？；\n]?")
# characters that are valid in Traditional text too, even though OpenCC maps them (台→臺, 布→佈, 范→範 …)
SHARED = set("台布范只干里后面才系制准冲丑斗谷松卷余云几了借千吃咸涂占卜表")
TERMS = {"軟件": "軟體", "信息": "資訊", "視頻": "影片", "默認": "預設", "數據集": "資料集", "數據": "資料", "網絡": "網路", "文本": "文字",
         "質量": "品質", "算法": "演算法", "函數": "函式", "變量": "變數", "字段": "欄位", "用戶": "使用者", "登錄": "登入", "屏幕": "螢幕",
         "打印": "列印", "運行": "執行", "創建": "建立", "保存": "儲存", "調用": "呼叫", "程序": "程式", "內存": "記憶體", "文件夾": "資料夾",
         "鏈接": "連結", "設置": "設定", "缺失值": "缺值", "樣本量": "樣本數", "回歸": "迴歸", "均值": "平均數", "方差": "變異數",
         "標準差": "標準差", "置信區間": "信賴區間", "顯著性水平": "顯著水準"}
REVERT = {"臺": "台", "分佈": "分布"}


@lru_cache
def _cc():  # type: ignore[no-untyped-def]
    if os.getenv("ADD_AGENT_ZH_CONVERT", "on") == "off":
        return None
    try:
        import opencc

        return opencc.OpenCC("s2tw")
    except Exception:  # noqa: BLE001 — package missing: answer unchanged (requirements.txt lists it)
        return None


@lru_cache(maxsize=4096)
def _is_simplified(ch: str) -> bool:
    cc = _cc()
    return bool(cc) and ch not in SHARED and "\u4e00" <= ch <= "\u9fff" and cc.convert(ch) != ch


def _convert_sentence(s: str) -> str:
    if not any(_is_simplified(c) for c in s):
        return s
    out = _cc().convert(s)
    for a, b in TERMS.items():
        out = out.replace(a, b)
    for a, b in REVERT.items():
        out = out.replace(a, b)
    return out


def _convert(text: str) -> str:
    return "".join(_convert_sentence(m.group(0)) for m in _SENTENCE.finditer(text) if m.group(0))


def to_traditional(text: str) -> str:
    if not _cc() or not text:
        return text
    out, last = [], 0
    for m in _PROTECT.finditer(text):
        out.append(_convert(text[last:m.start()]))
        out.append(m.group(0))
        last = m.end()
    out.append(_convert(text[last:]))
    return "".join(out)


def available() -> bool:
    return _cc() is not None
