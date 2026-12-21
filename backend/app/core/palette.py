"""Chart color *tokens* for server-generated figures.

The hex values below are stable identifiers stored inside saved figures (they never change, so old charts keep
working). They are mapped to the active theme when a chart is shown: the browser does it in PlotChart.vue
(dark / light from the theme switch) and HTML exports (reports, dashboards) use THEMES["light"] via remap().
Theme values were checked with the dataviz palette validator (lightness band, chroma floor, CVD and
normal-vision separation, contrast against the panel) — see docs/decisions/0012-themes.md.
"""
from __future__ import annotations

SERIES = ["#a395e8", "#e2a3c7", "#7fbfbf", "#e3c08a", "#8fa9e6", "#9fcfa3", "#e48f8f", "#c8c0d8"]
PANEL = "#24212e"
RAISED = "#2e2a3a"
PRIMARY = SERIES[0]
NEGATIVE = "#e48f8f"
HIGHLIGHT = "#ef8a8a"  # anomalies / alerts

DIVERGING = [[0.0, NEGATIVE], [0.5, RAISED], [1.0, PRIMARY]]
SEQUENTIAL = [[0.0, PANEL], [1.0, PRIMARY]]


# token -> theme color. Order of SERIES maps to the validated categorical order:
# violet, ochre, teal, plum, blue, green; slot 7 (= NEGATIVE) maps to danger, slot 8 to a neutral "other".
THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "#a395e8": "#a58cd3", "#e2a3c7": "#9e7027", "#7fbfbf": "#36b0aa", "#e3c08a": "#a2597d",
        "#8fa9e6": "#60a2d8", "#9fcfa3": "#57894c", "#e48f8f": "#e0928f", "#c8c0d8": "#8a8496",
        "#24212e": "#28252e", "#2e2a3a": "#332f3a", "#ef8a8a": "#e0928f",
    },
    "light": {
        "#a395e8": "#7457a3", "#e2a3c7": "#bd8630", "#7fbfbf": "#009b95", "#e3c08a": "#94436d",
        "#8fa9e6": "#478cc4", "#9fcfa3": "#3f7932", "#e48f8f": "#b0484b", "#c8c0d8": "#9a93a3",
        "#24212e": "#ffffff", "#2e2a3a": "#ece8ef", "#ef8a8a": "#b0484b",
    },
}


def remap(obj, theme: str = "light"):
    """Return a copy of a Plotly figure (any JSON) with token colors replaced by the theme's colors."""
    table = THEMES[theme]
    if isinstance(obj, str):
        return table.get(obj.lower(), obj)
    if isinstance(obj, list):
        return [remap(x, theme) for x in obj]
    if isinstance(obj, dict):
        return {k: remap(v, theme) for k, v in obj.items()}
    return obj
