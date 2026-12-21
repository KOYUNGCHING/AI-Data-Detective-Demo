"""§95 R-07/R-08: data-quality findings read in Chinese, and date fixes carry the day/month order."""
import pandas as pd

from app.data_engine.cleaning import convert_type
from app.data_engine.messages_zh import CHECK_LABEL, zh
from app.data_engine.profiling import profile_dataframe
from app.investigation.risk import _auto_fix


def test_every_issue_has_chinese_text():
    df = pd.DataFrame({
        "area": ["10坪", "33 m2", "12坪", "15坪", "9坪"] * 4,
        "flag": ["Y", "yes", "N", "no", "是"] * 4,
        "dist": ["大安", "大安區", "信義", "信義區", "中山"] * 4,
        "n": [1, None, 3, 4, 5] * 4,
    })
    issues = profile_dataframe(df)["quality_issues"]
    assert issues
    for i in issues:
        assert i["message"] and i["message_zh"]
        assert i["message_zh"] != i["message"], i["check"]
        assert i["check"] in CHECK_LABEL


def test_unknown_check_falls_back_to_english():
    assert zh("something_new", "raw text", {}) == "raw text"
    assert zh("duplicates", "raw", {}) == "raw"  # missing details → no crash, English kept


def test_ambiguous_dates_fix_uses_day_first_evidence():
    fix = _auto_fix({"check": "ambiguous_dates", "column": "d", "details": {"day_first_evidence": 3, "month_first_evidence": 0}})
    assert fix and fix["params"]["dayfirst"] is True
    out = convert_type(pd.DataFrame({"d": ["05-03-2024", "25-03-2024"]}), fix["params"])[0]
    assert out["d"].dt.month.tolist() == [3, 3]
