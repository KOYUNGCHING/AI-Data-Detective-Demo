"""Spec §95 round 1: palette remap for light exports, report summary without empty brackets."""
from app.core.palette import SERIES, THEMES, remap


def test_remap_replaces_tokens_everywhere():
    fig = {"data": [{"marker": {"color": SERIES[0].upper()}, "line": {"color": [SERIES[1], "#123456"]}}],
           "layout": {"coloraxis": {"colorscale": [[0, "#24212e"], [1, SERIES[0]]]}}}
    out = remap(fig, "light")
    assert out["data"][0]["marker"]["color"] == THEMES["light"][SERIES[0]]
    assert out["data"][0]["line"]["color"] == [THEMES["light"][SERIES[1]], "#123456"]
    assert out["layout"]["coloraxis"]["colorscale"][0][1] == "#ffffff"
    assert fig["data"][0]["marker"]["color"] == SERIES[0].upper()  # input untouched


def test_every_token_has_both_themes():
    for t in ("dark", "light"):
        for token in [*SERIES, "#24212e", "#2e2a3a", "#ef8a8a"]:
            assert token in THEMES[t]
