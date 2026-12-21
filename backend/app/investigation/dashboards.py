"""Phase 5 — dashboards (spec §48–§53).

A dashboard is a 12-column grid of widgets. Widgets are either **snapshots** of existing artifacts (chart,
evidence — always tied to the data version they were made from) or **live** queries recomputed on every view
(KPI, SQL table, risk summary) that respect the dashboard filters. Every widget reports its data version and
whether that version is still the dataset's active one, so old numbers are never shown as current.

Edits use optimistic concurrency: every change must send the `revision` it read; a stale revision is
409 REVISION_CONFLICT (two tabs editing the same dashboard cannot silently overwrite each other).
"""
from __future__ import annotations

import json
from typing import Any

import pandas as pd
from sqlalchemy import select

from ..core.config import get_settings
from ..core.errors import AppError
from ..core.responses import new_id
from ..core.scope import current_user_id, current_workspace_id
from ..data_engine.sql_engine import execute_sql, view_name_for
from ..data_engine.utils import safe_float, to_jsonable
from ..storage import datasets as svc
from ..storage import files
from ..storage.artifacts import artifact_key, get_artifact_store
from ..storage.db import (
    Case,
    Chart,
    Dashboard,
    DashboardRevision,
    DashboardWidget,
    Dataset,
    DatasetVersion,
    EvidenceItem,
    session_scope,
    utcnow,
)
from ..storage.scope import get_scoped, version_ids
from .evidence import evidence_dict

WIDGET_TYPES = {"chart": "snapshot", "evidence": "snapshot", "kpi": "live", "table": "live", "text": "static", "risk_summary": "live"}
AGGS = ("count", "mean", "median", "sum", "min", "max", "nunique")
FILTER_OPS = ("eq", "neq", "in", "gte", "lte", "between")
DEFAULT_SIZE = {"chart": (6, 5), "evidence": (6, 5), "kpi": (3, 2), "table": (6, 5), "text": (6, 2), "risk_summary": (4, 4)}
COLS = 12


# ---------------------------------------------------------------- layout helpers
def _clean_layout(layout: list[dict[str, Any]], widget_ids: set[str]) -> list[dict[str, Any]]:
    out, seen = [], set()
    for item in layout or []:
        wid = str(item.get("widget_id", ""))
        if wid not in widget_ids or wid in seen:
            continue
        seen.add(wid)
        w = int(min(COLS, max(2, int(item.get("w", 4)))))
        h = int(min(20, max(1, int(item.get("h", 3)))))
        x = int(min(COLS - w, max(0, int(item.get("x", 0)))))
        y = int(max(0, int(item.get("y", 0))))
        out.append({"widget_id": wid, "x": x, "y": y, "w": w, "h": h})
    return compact(out)


def compact(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Gravity compaction: move every widget up as far as possible without overlapping (like GridStack)."""
    placed: list[dict[str, Any]] = []

    def hits(a: dict[str, Any], b: dict[str, Any]) -> bool:
        return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]

    for it in sorted(items, key=lambda i: (i["y"], i["x"])):
        cur = dict(it)
        cur["y"] = 0
        while any(hits(cur, p) for p in placed):
            cur["y"] += 1
        placed.append(cur)
    return placed


def _next_slot(layout: list[dict[str, Any]], w: int, h: int) -> dict[str, int]:
    bottom = max((i["y"] + i["h"] for i in layout), default=0)
    for y in range(bottom + 1):
        for x in range(0, COLS - w + 1):
            cand = {"x": x, "y": y, "w": w, "h": h}
            if not any(cand["x"] < i["x"] + i["w"] and i["x"] < cand["x"] + w and cand["y"] < i["y"] + i["h"] and i["y"] < cand["y"] + h for i in layout):
                return cand
    return {"x": 0, "y": bottom, "w": w, "h": h}


# ---------------------------------------------------------------- CRUD
def dashboard_dict(d: Dashboard) -> dict[str, Any]:
    return {"id": d.id, "workspace_id": d.workspace_id, "case_id": d.case_id, "title": d.title, "description": d.description,
            "layout": d.layout or [], "filters": d.filters or [], "revision": d.revision, "visibility": d.visibility,
            "published_revision": d.published_revision, "created_by": d.created_by, "created_at": d.created_at.isoformat(),
            "updated_at": d.updated_at.isoformat()}


def widget_dict(w: DashboardWidget) -> dict[str, Any]:
    return {"id": w.id, "type": w.type, "title": w.title, "source_type": w.source_type, "source_id": w.source_id, "config": w.config or {},
            "refresh_mode": w.refresh_mode, "dataset_version_id": w.dataset_version_id}


def _check_revision(d: Dashboard, revision: int | None) -> None:
    if revision is None or int(revision) != d.revision:
        raise AppError("REVISION_CONFLICT", "這個 Dashboard 已在別處被修改（例如另一個分頁）。請重新載入後再編輯。", status_code=409,
                       details={"current_revision": d.revision})


def create(title: str, case_id: str | None = None, description: str = "") -> dict[str, Any]:
    with session_scope() as s:
        if case_id:
            get_scoped(s, Case, case_id, "Case")
        did = new_id("dash")
        s.add(Dashboard(id=did, workspace_id=current_workspace_id(), case_id=case_id, title=title.strip()[:200] or "未命名 Dashboard",
                        description=description[:2000], layout=[], filters=[], revision=1, created_by=current_user_id()))
    return get(did)


def list_all(case_id: str | None = None) -> list[dict[str, Any]]:
    with session_scope() as s:
        q = select(Dashboard).where(Dashboard.workspace_id == current_workspace_id()).order_by(Dashboard.updated_at.desc())
        if case_id:
            q = q.where(Dashboard.case_id == case_id)
        return [dashboard_dict(d) for d in s.scalars(q).all()]


def get(did: str, resolve: bool = True) -> dict[str, Any]:
    with session_scope() as s:
        d = get_scoped(s, Dashboard, did, "Dashboard")
        out = dashboard_dict(d)
        widgets = [widget_dict(w) for w in s.scalars(select(DashboardWidget).where(DashboardWidget.dashboard_id == did)).all()]
    if resolve:
        for w in widgets:
            w["data"] = resolve_widget(w, out["filters"])
    out["widgets"] = widgets
    return out


def update(did: str, revision: int, patch: dict[str, Any]) -> dict[str, Any]:
    allowed = {"title", "description", "filters", "visibility", "case_id"}
    bad = set(patch) - allowed
    if bad:
        raise AppError("FIELD_NOT_EDITABLE", f"Cannot edit: {', '.join(sorted(bad))}")
    with session_scope() as s:
        d = get_scoped(s, Dashboard, did, "Dashboard")
        _check_revision(d, revision)
        if "filters" in patch:
            patch["filters"] = _clean_filters(patch["filters"])
        if patch.get("case_id"):
            get_scoped(s, Case, patch["case_id"], "Case")
        for k, v in patch.items():
            setattr(d, k, v)
        d.revision += 1
        d.updated_at = utcnow()
    return get(did)


def save_layout(did: str, revision: int, layout: list[dict[str, Any]]) -> dict[str, Any]:
    with session_scope() as s:
        d = get_scoped(s, Dashboard, did, "Dashboard")
        _check_revision(d, revision)
        ids = set(s.scalars(select(DashboardWidget.id).where(DashboardWidget.dashboard_id == did)).all())
        d.layout = _clean_layout(layout, ids)
        d.revision += 1
        d.updated_at = utcnow()
        return dashboard_dict(d)


def _clean_filters(filters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for f in filters or []:
        if f.get("op") not in FILTER_OPS or not f.get("column"):
            raise AppError("INVALID_FILTER", f"Filter op must be one of {', '.join(FILTER_OPS)} and needs a column")
        out.append({"column": str(f["column"])[:255], "op": f["op"], "value": f.get("value")})
    return out[:10]


def add_widget(did: str, revision: int, wtype: str, title: str = "", source_type: str | None = None, source_id: str | None = None,
               config: dict[str, Any] | None = None, w: int | None = None, h: int | None = None) -> dict[str, Any]:
    if wtype not in WIDGET_TYPES:
        raise AppError("INVALID_WIDGET", f"type must be one of {', '.join(WIDGET_TYPES)}")
    config = dict(config or {})
    with session_scope() as s:
        d = get_scoped(s, Dashboard, did, "Dashboard")
        _check_revision(d, revision)
        vid = None
        if wtype == "chart":
            c = get_scoped(s, Chart, str(source_id), "Chart")
            vid, title, source_type = c.dataset_version_id, title or c.title, "chart"
        elif wtype == "evidence":
            e = get_scoped(s, EvidenceItem, str(source_id), "Evidence")
            vid, title, source_type = e.dataset_version_id, title or e.title, "evidence"
        elif wtype in ("kpi", "table"):
            ds = svc.get_dataset(str(config.get("dataset_id", "")))  # scope check
            config["dataset_id"] = ds.id
            if wtype == "kpi":
                if config.get("agg") not in AGGS:
                    raise AppError("INVALID_WIDGET", f"agg must be one of {', '.join(AGGS)}")
                if config["agg"] != "count" and not config.get("column"):
                    raise AppError("INVALID_WIDGET", "KPI needs a column")
                agg_zh = {"count": "列數", "mean": "平均", "median": "中位數", "sum": "總和", "min": "最小", "max": "最大", "nunique": "不重複數"}
                title = title or (f"{agg_zh.get(config['agg'], config['agg'])} {config['column']}" if config.get("column") else "列數")
            else:
                if not str(config.get("sql", "")).strip():
                    raise AppError("INVALID_WIDGET", "Table widget needs a SQL query")
                q = " ".join(str(config["sql"]).split())
                title = title or (q if len(q) <= 30 else q[:29] + "…")
        elif wtype == "risk_summary":
            cid = config.get("case_id") or d.case_id
            if not cid:
                raise AppError("INVALID_WIDGET", "Risk summary needs a case")
            get_scoped(s, Case, cid, "Case")
            config["case_id"], title = cid, title or "風險摘要"
        elif wtype == "text":
            config["markdown"] = str(config.get("markdown", ""))[:10_000]
            title = title or "說明"
        wid = new_id("wdg")
        s.add(DashboardWidget(id=wid, dashboard_id=did, type=wtype, title=title[:300], source_type=source_type, source_id=source_id,
                              config=to_jsonable(config), refresh_mode="live" if WIDGET_TYPES[wtype] == "live" else "snapshot", dataset_version_id=vid))
        dw, dh = DEFAULT_SIZE[wtype]
        slot = _next_slot(d.layout or [], int(w or dw), int(h or dh))
        d.layout = [*(d.layout or []), {"widget_id": wid, **slot}]
        d.revision += 1
        d.updated_at = utcnow()
    return get(did)


def update_widget(wid: str, revision: int, patch: dict[str, Any]) -> dict[str, Any]:
    with session_scope() as s:
        w = get_scoped(s, DashboardWidget, wid, "DashboardWidget")
        d = s.get(Dashboard, w.dashboard_id)
        assert d is not None
        _check_revision(d, revision)
        if "title" in patch:
            w.title = str(patch["title"])[:300]
        if "config" in patch:
            cfg = {**(w.config or {}), **(patch["config"] or {})}
            if w.type == "kpi" and cfg.get("agg") not in AGGS:
                raise AppError("INVALID_WIDGET", f"agg must be one of {', '.join(AGGS)}")
            w.config = to_jsonable(cfg)
        d.revision += 1
        d.updated_at = utcnow()
        did = d.id
    return get(did)


def delete_widget(wid: str, revision: int) -> dict[str, Any]:
    with session_scope() as s:
        w = get_scoped(s, DashboardWidget, wid, "DashboardWidget")
        d = s.get(Dashboard, w.dashboard_id)
        assert d is not None
        _check_revision(d, revision)
        d.layout = compact([i for i in d.layout or [] if i["widget_id"] != wid])
        d.revision += 1
        d.updated_at = utcnow()
        did = d.id
        s.delete(w)
    return get(did)


def delete(did: str) -> dict[str, Any]:
    with session_scope() as s:
        d = get_scoped(s, Dashboard, did, "Dashboard")
        s.delete(d)
    return {"deleted": did}


# ---------------------------------------------------------------- data
def _version_info(s: Any, vid: str | None) -> dict[str, Any]:
    if not vid:
        return {"dataset_version_id": None, "version_number": None, "version_status": None}
    v = s.get(DatasetVersion, vid)
    ds = s.get(Dataset, v.dataset_id) if v else None
    return {"dataset_version_id": vid, "version_number": v.version_number if v else None, "dataset_name": ds.name if ds else None,
            "version_status": "missing" if v is None else "current" if ds and ds.active_version_id == vid else "older_version"}


def apply_filters(df: pd.DataFrame, filters: list[dict[str, Any]]) -> tuple[pd.DataFrame, list[dict[str, Any]], list[str]]:
    applied, skipped = [], []
    for f in filters or []:
        col, op, val = f["column"], f["op"], f.get("value")
        if col not in df.columns:
            skipped.append(col)
            continue
        s = df[col]
        num = pd.to_numeric(s, errors="coerce")
        def cmp(v: Any) -> Any:
            return float(v) if isinstance(v, (int, float)) or (isinstance(v, str) and v.replace(".", "", 1).lstrip("-").isdigit()) else v
        if op == "eq":
            m = s.astype("string") == str(val)
        elif op == "neq":
            m = s.astype("string") != str(val)
        elif op == "in":
            m = s.astype("string").isin([str(x) for x in (val if isinstance(val, list) else str(val).split(","))])
        elif op in ("gte", "lte"):
            v = cmp(val)
            target = num if isinstance(v, float) else pd.to_datetime(s, errors="coerce", format="mixed")
            v = v if isinstance(v, float) else pd.to_datetime(v, errors="coerce")
            m = target >= v if op == "gte" else target <= v
        else:  # between
            lo, hi = (val or [None, None])[:2]
            m = (num >= float(lo)) & (num <= float(hi))
        df = df.loc[m.fillna(False).astype(bool)]
        applied.append(f)
    return df, applied, skipped


def _live_df(dataset_id: str, pinned: str | None) -> tuple[DatasetVersion, pd.DataFrame]:
    v = svc.get_version(dataset_id, pinned or None)
    return v, files.read_version(v.id)


def resolve_widget(w: dict[str, Any], filters: list[dict[str, Any]]) -> dict[str, Any]:
    """Data for one widget. Never raises: a broken widget shows its error instead of breaking the page."""
    try:
        with session_scope() as s:
            t, cfg = w["type"], w["config"] or {}
            if t == "chart":
                c = s.get(Chart, w["source_id"])
                if c is None:
                    return {"error": "來源圖表已被刪除", "filterable": False}
                return {"spec": c.spec, "kind": c.source_kind, "filterable": False, **_version_info(s, c.dataset_version_id)}
            if t == "evidence":
                e = s.get(EvidenceItem, w["source_id"])
                if e is None:
                    return {"error": "這個證據已從證據板移除", "filterable": False}
                return {"evidence": evidence_dict(s, e), "filterable": False, **_version_info(s, e.dataset_version_id)}
            if t == "text":
                return {"markdown": cfg.get("markdown", ""), "filterable": False}
            if t == "risk_summary":
                from .risk import list_risks

                r = list_risks(cfg["case_id"])
                return {"summary": r["summary"], "last_scan_at": r["last_scan_at"], "top": [x for x in r["items"] if x["status"] == "open"][:5], "filterable": False}
        v, df = _live_df(cfg["dataset_id"], cfg.get("version_id"))
        df, applied, skipped = apply_filters(df, filters)
        with session_scope() as s:
            meta = _version_info(s, v.id)
        if t == "kpi":
            col, agg = cfg.get("column"), cfg["agg"]
            if agg == "count":
                val = int(len(df))
            else:
                if col not in df.columns:
                    return {"error": f"欄位 {col} 不在目前版本中", **meta}
                x = df[col] if agg == "nunique" else pd.to_numeric(df[col], errors="coerce")
                val = safe_float(getattr(x, agg)()) if agg != "nunique" else int(x.nunique())
            return {"value": val, "rows": int(len(df)), "filterable": True, "filters_applied": applied, "filters_skipped": skipped, **meta}
        st = get_settings()
        ds_name = svc.get_dataset(cfg["dataset_id"]).name
        res = execute_sql(cfg["sql"], {"data": df, view_name_for(ds_name): df}, row_limit=int(min(500, cfg.get("limit", 100))),
                          timeout_s=st.sql_timeout_s, memory_limit=st.sql_memory_limit)
        return {"columns": [c["name"] for c in res.columns], "rows": to_jsonable(res.rows), "truncated": res.truncated, "filterable": True,
                "filters_applied": applied, "filters_skipped": skipped, **meta}
    except AppError as e:
        return {"error": e.message}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}


def filter_columns(did: str) -> list[dict[str, Any]]:
    """Columns usable as dashboard filters: those of the datasets behind live widgets."""
    d = get(did, resolve=False)
    out: dict[str, dict[str, Any]] = {}
    for w in d["widgets"]:
        if w["type"] in ("kpi", "table"):
            v, df = _live_df(w["config"]["dataset_id"], w["config"].get("version_id"))
            for c in df.columns:
                if c in out:
                    continue
                s = df[c]
                num = pd.api.types.is_numeric_dtype(s)
                out[c] = {"column": c, "kind": "numeric" if num else "category",
                          "values": [] if num else [str(x) for x in s.dropna().astype(str).value_counts().head(30).index],
                          "min": safe_float(s.min()) if num else None, "max": safe_float(s.max()) if num else None}
    return list(out.values())


# ---------------------------------------------------------------- publish & export
def publish(did: str, note: str = "") -> dict[str, Any]:
    d = get(did)
    with session_scope() as s:
        dd = get_scoped(s, Dashboard, did, "Dashboard")
        s.add(DashboardRevision(id=new_id("drev"), dashboard_id=did, revision=dd.revision, snapshot=to_jsonable(d), note=note[:1000],
                                published_by=current_user_id()))
        dd.published_revision = dd.revision
    return {**get(did, resolve=False), "published": True}


def revisions(did: str) -> list[dict[str, Any]]:
    with session_scope() as s:
        get_scoped(s, Dashboard, did, "Dashboard")
        return [{"id": r.id, "revision": r.revision, "note": r.note, "published_by": r.published_by, "created_at": r.created_at.isoformat()}
                for r in s.scalars(select(DashboardRevision).where(DashboardRevision.dashboard_id == did).order_by(DashboardRevision.created_at.desc())).all()]


def _render_cards(d: dict[str, Any]) -> list[str]:
    from .reports import _chart, _snapshot_html, _table, esc, md

    order = {i["widget_id"]: i for i in d["layout"]}
    cards = []
    for w in sorted(d["widgets"], key=lambda w: (order.get(w["id"], {}).get("y", 99), order.get(w["id"], {}).get("x", 0))):
        pos, data = order.get(w["id"], {"w": 6, "h": 4}), w["data"]
        ver = f'資料版本 v{esc(data.get("version_number"))}（{"目前" if data.get("version_status") == "current" else "舊版本"}）' if data.get("version_number") else ""
        if data.get("error"):
            body = f'<p class="warn">{esc(data["error"])}</p>'
        elif w["type"] == "chart":
            body = _chart(data.get("spec"), f"c_{w['id']}")
        elif w["type"] == "evidence":
            ev = data["evidence"]
            body = (f'<p class="claim">{esc(ev.get("claim"))}</p>' if ev.get("claim") else "") + _snapshot_html(ev, {})
        elif w["type"] == "kpi":
            body = f'<p style="font-size:34px;margin:6px 0">{esc(data.get("value"))}</p><p class="muted">{esc(data.get("rows"))} 列</p>'
        elif w["type"] == "table":
            body = _table(data.get("columns", []), data.get("rows", [])[:30])
        elif w["type"] == "risk_summary":
            body = _table(["面向", "未處理"], [[v["label"], v["open"]] for v in data["summary"]["by_dimension"].values()])
        else:
            body = md(data.get("markdown", ""))
        cards.append(f'<article class="ev" style="grid-column: span {min(12, pos["w"])}"><header><h4>{esc(w["title"])}</h4></header>{body}<p class="src">{ver}</p></article>')
    return cards


def report_fragment(did: str, case_id: str | None = None) -> str:
    """A scoped, live dashboard snapshot embedded in a report preview/render.

    Live widgets are recomputed when the report is rendered; snapshot widgets keep their source version.
    """
    d = get(did)
    if case_id is not None and d["case_id"] != case_id:
        raise AppError("DASHBOARD_OTHER_CASE", "報告只能引用同一案件的 Dashboard。")
    return report_fragment_snapshot(d, frozen=False)


def report_fragment_snapshot(d: dict[str, Any], frozen: bool = True) -> str:
    """Render already-resolved dashboard data; formal report revisions use this immutable path."""
    from .reports import esc, md

    did = d["id"]
    flt = "；".join(f"{f['column']} {f['op']} {json.dumps(f.get('value'), ensure_ascii=False)}" for f in d["filters"]) or "無"
    note = "元件已封存於本次報告修訂" if frozen else "即時元件於本次報告產生時重新計算"
    return (f'<article class="dashboard-block" data-dashboard-id="{esc(did)}"><h3>{esc(d["title"])}</h3>'
            f'<p class="meta">Dashboard {esc(did)} r{d["revision"]}｜篩選：{esc(flt)}｜{note}</p>'
            f'{md(d["description"]) if d["description"] else ""}<div class="dashboard-grid">{"".join(_render_cards(d))}</div></article>')


def render_html(did: str, inline_plotly: bool = True) -> str:
    from .reports import CHART_JS, CSS, app_version, esc, md

    d = get(did)
    cards = _render_cards(d)
    js = ""
    if any('class="chart"' in c for c in cards):
        if inline_plotly:
            from plotly.offline import get_plotlyjs

            js = f"<script>{get_plotlyjs()}</script><script>{CHART_JS}</script>"
        else:
            js = f'<script src="/api/v1/assets/plotly.min.js"></script><script>{CHART_JS}</script>'
    flt = "；".join(f"{f['column']} {f['op']} {json.dumps(f.get('value'), ensure_ascii=False)}" for f in d["filters"]) or "無"
    return f"""<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8"><title>{esc(d['title'])}</title><style>{CSS}
body{{max-width:1280px}}.grid{{display:grid;grid-template-columns:repeat(12,1fr);gap:12px}}.ev{{margin:0}}@media(max-width:800px){{.ev{{grid-column:span 12!important}}}}</style></head><body>
<div class="toolbar"><button onclick="window.print()">列印／存成 PDF</button></div><h1>{esc(d['title'])}</h1>
<p class="meta">Dashboard {esc(d['id'])} r{d['revision']}｜篩選：{esc(flt)}｜AI Data Detective {esc(app_version())}｜產生於 {utcnow().strftime('%Y-%m-%d %H:%M UTC')}</p>
{md(d['description']) if d['description'] else ''}<div class="grid">{''.join(cards)}</div>
<p class="meta">即時元件（KPI、表格、風險摘要）的數字是匯出當下計算的；圖表與證據是建立時的快照。相關不代表因果。</p>{js}</body></html>"""


def export_html(did: str) -> dict[str, Any]:
    page = render_html(did, inline_plotly=True)
    with session_scope() as s:
        d = get_scoped(s, Dashboard, did, "Dashboard")
        key = artifact_key("dashboards", f"{did}-r{d.revision}", "html", workspace_id=d.workspace_id)
    ref = get_artifact_store().put(page.encode("utf-8"), key, "text/html; charset=utf-8")
    return {"artifact": ref.to_dict(), "revision": d.revision}


def exported_html(did: str, revision: int) -> bytes:
    with session_scope() as s:
        d = get_scoped(s, Dashboard, did, "Dashboard")
        key = artifact_key("dashboards", f"{did}-r{revision}", "html", workspace_id=d.workspace_id)
    with get_artifact_store().get(key) as f:
        return f.read()




SOURCE_LABEL = {"statistics": "統計檢定", "eda": "Auto EDA", "experiment": "機器學習", "explanation": "SHAP 解釋",
                "comparison": "實驗比較", "python": "Python"}


def chart_sources(dataset_id: str | None = None, limit: int = 80) -> list[dict[str, Any]]:
    """Recent charts the current workspace produced (newest first), for the dashboard's「加入元件」drawer.

    Only metadata is returned; the spec is resolved when the widget is added.
    """
    with session_scope() as s:
        vids = select(DatasetVersion.id).where(DatasetVersion.id.in_(version_ids()))
        if dataset_id:
            svc.get_dataset(dataset_id)  # scope check
            vids = vids.where(DatasetVersion.dataset_id == dataset_id)
        versions = {v.id: v for v in s.scalars(select(DatasetVersion).where(DatasetVersion.id.in_(vids)))}
        rows = s.scalars(select(Chart).where(Chart.dataset_version_id.in_(list(versions))).order_by(Chart.created_at.desc()).limit(limit))
        return [{"id": c.id, "title": c.title or "（未命名圖表）", "source_kind": c.source_kind,
                 "source_label": SOURCE_LABEL.get(c.source_kind, c.source_kind), "dataset_version_id": c.dataset_version_id,
                 "version_number": versions[c.dataset_version_id].version_number if c.dataset_version_id in versions else None,
                 "created_at": c.created_at.isoformat()} for c in rows]
