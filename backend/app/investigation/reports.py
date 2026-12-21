"""Investigation reports (spec §22.4, Epic D): fixed sections, editable text, chosen evidence, HTML output.

* Sections 7 (Risks & Limitations) and 8 (Reproducibility) cannot be hidden — a report must always say
  what could be wrong and how to reproduce it (spec §82 "報告過度自信").
* `preview` renders on the fly and references plotly.js from the API; `render` writes a self-contained
  HTML file (plotly.js inlined, works offline) through the ArtifactStore. Formal publish freezes resolved
  Dashboard data and writes immutable HTML + server-side Chromium PDF artifacts.
* Edits use optimistic concurrency: PATCH must send the `revision` it read.
"""
from __future__ import annotations

import hashlib
import html
import json
import platform
import re
from functools import lru_cache
from typing import Any

from sqlalchemy import select

from app.data_engine.messages_zh import CHECK_LABEL

from ..core.errors import AppError, not_found
from ..core.responses import new_id
from ..core.scope import current_user_id, current_workspace_id
from ..data_engine.utils import to_jsonable
from ..storage import datasets as svc
from ..storage.artifacts import artifact_key, get_artifact_store
from ..storage.db import (
    Case,
    Dashboard,
    Dataset,
    DatasetVersion,
    EvidenceItem,
    Experiment,
    Report,
    ReportRevision,
    ReportTemplate,
    RiskFinding,
    session_scope,
    utcnow,
)
from ..storage.scope import get_scoped
from .cases import get_case, touch
from .evidence import evidence_dict
from .risk import DIMENSIONS, SEVERITY_ORDER

TEMPLATE_VERSION = "case-v2"
REQUIRED = {"risks_limitations", "reproducibility"}
SECTIONS: list[tuple[str, str, tuple[str, ...] | None]] = [  # key, title, evidence types shown by default (None = none)
    ("executive_summary", "摘要（Executive Summary）", None),
    ("question_dataset", "問題與資料（Question & Dataset）", None),
    ("data_quality", "資料品質與清理（Data Quality & Cleaning）", ("profile", "risk_finding")),
    ("evidence", "證據（Evidence）", ("chart", "query", "python_run", "analysis_run:eda", "agent_run")),
    ("statistical_findings", "統計發現（Statistical Findings）", ("analysis_run:stat",)),
    ("model_xai", "模型與解釋（Model & XAI）", ("experiment", "feature_set")),
    ("dashboards", "Dashboard 摘要", None),
    ("risks_limitations", "風險與限制（Risks & Limitations）", None),
    ("reproducibility", "重現資訊（Reproducibility）", None),
]
REPORT_TEMPLATES: dict[str, dict[str, Any]] = {
    "full": {
        "name": "完整調查報告", "description": "問題、資料品質、證據、統計、模型、Dashboard、風險與重現資訊全部保留。",
        "visible": {k for k, _, _ in SECTIONS},
    },
    "executive": {
        "name": "管理摘要", "description": "聚焦結論、關鍵證據與 Dashboard，適合簡報與決策審閱。",
        "visible": {"executive_summary", "question_dataset", "evidence", "dashboards", *REQUIRED},
    },
    "data-quality": {
        "name": "資料品質報告", "description": "聚焦資料品質、清理紀錄、風險與可重現性。",
        "visible": {"executive_summary", "question_dataset", "data_quality", "evidence", *REQUIRED},
    },
    "model": {
        "name": "模型評估報告", "description": "聚焦統計、模型解釋、Dashboard、限制與重現資訊。",
        "visible": {"executive_summary", "question_dataset", "statistical_findings", "model_xai", "dashboards", *REQUIRED},
    },
}
STANCE_LABEL = {"supports": "支持", "contradicts": "反駁", "contextual": "背景", "inconclusive": "無定論"}
HYP_LABEL = {"untested": "未檢驗", "supported": "獲得支持", "refuted": "被反駁", "inconclusive": "無定論"}
SEV_LABEL = {"blocked": "阻擋", "error": "錯誤", "warning": "警告", "info": "提示"}
STANDARD_CAVEATS = [
    "統計檢定與模型只能說明資料中的關聯或差異，沒有實驗設計時不能證明因果。",
    "所有數字都由平台的分析工具實際計算；文字解讀由使用者（或 Agent）撰寫，請以數字為準。",
]


def list_templates() -> list[dict[str, Any]]:
    built_in = [{"id": key, "name": value["name"], "description": value["description"], "built_in": True}
                for key, value in REPORT_TEMPLATES.items()]
    with session_scope() as s:
        custom = s.scalars(select(ReportTemplate).where(ReportTemplate.workspace_id == current_workspace_id())
                           .order_by(ReportTemplate.updated_at.desc())).all()
        return [*built_in, *[{"id": x.id, "name": x.name, "description": x.description, "built_in": False,
                             "sections": _validate_sections(x.sections)} for x in custom]]


def default_sections(template_id: str = "full", dashboard_ids: list[str] | None = None) -> list[dict[str, Any]]:
    template = REPORT_TEMPLATES.get(template_id)
    if template is None:
        with session_scope() as s:
            custom = get_scoped(s, ReportTemplate, template_id, "ReportTemplate")
            sections = _validate_sections(custom.sections)
        for sec in sections:
            if sec["key"] == "dashboards" and dashboard_ids:
                sec["dashboard_ids"] = list(dashboard_ids)
        return sections
    return [{"key": k, "title": t, "visible": k in template["visible"], "position": i, "text": "", "evidence_ids": None,
             "dashboard_ids": list(dashboard_ids or []) if k == "dashboards" else []} for i, (k, t, _) in enumerate(SECTIONS)]


def _template_id(version: str) -> str:
    return version.split(":", 1)[1] if ":" in version else "full"


def report_dict(r: Report) -> dict[str, Any]:
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    return {"id": r.id, "workspace_id": r.workspace_id, "case_id": r.case_id, "title": r.title, "sections": _validate_sections(r.sections),
            "status": r.status, "template_version": r.template_version, "revision": r.revision, "artifact": r.artifact,
            "rendered_at": iso(r.rendered_at), "published_revision": r.published_revision, "locked_at": iso(r.locked_at),
            "locked_by": r.locked_by, "created_by": r.created_by, "created_at": iso(r.created_at), "updated_at": iso(r.updated_at),
            "required_sections": sorted(REQUIRED), "template_id": _template_id(r.template_version)}


def create_report(case_id: str, title: str | None = None, template_id: str = "full", dashboard_ids: list[str] | None = None) -> dict[str, Any]:
    dashboard_ids = list(dict.fromkeys(dashboard_ids or []))[:20]
    with session_scope() as s:
        c = get_scoped(s, Case, case_id, "Case")
        for did in dashboard_ids:
            d = get_scoped(s, Dashboard, did, "Dashboard")
            if d.case_id != case_id:
                raise AppError("DASHBOARD_OTHER_CASE", "報告只能引用同一案件的 Dashboard。")
        rid = new_id("rep")
        s.add(Report(id=rid, workspace_id=current_workspace_id(), case_id=case_id, title=(title or f"{c.title} 調查報告")[:300],
                     sections=default_sections(template_id, dashboard_ids), status="draft",
                     template_version=f"{TEMPLATE_VERSION}:{template_id}" if template_id in REPORT_TEMPLATES else f"custom:{template_id}",
                     revision=1, created_by=current_user_id()))
    touch(case_id)
    return get_report(rid)


def get_report(rid: str) -> dict[str, Any]:
    with session_scope() as s:
        return report_dict(get_scoped(s, Report, rid, "Report"))


def list_reports(case_id: str | None = None) -> list[dict[str, Any]]:
    with session_scope() as s:
        q = select(Report).where(Report.workspace_id == current_workspace_id()).order_by(Report.updated_at.desc())
        if case_id:
            q = q.where(Report.case_id == case_id)
        return [report_dict(r) for r in s.scalars(q).all()]


def update_report(rid: str, revision: int, title: str | None = None, sections: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    with session_scope() as s:
        r = get_scoped(s, Report, rid, "Report")
        if r.locked_at:
            raise AppError("REPORT_LOCKED", "正式發布的報告已鎖定；請先解除鎖定再編輯。", status_code=409)
        if revision != r.revision:
            raise AppError("REVISION_CONFLICT", "這份報告已在別處被修改，請重新載入後再編輯。", status_code=409,
                           details={"current_revision": r.revision})
        if title is not None:
            r.title = title.strip()[:300] or r.title
        if sections is not None:
            checked = _validate_sections(sections)
            for sec in checked:
                for did in sec.get("dashboard_ids") or []:
                    d = get_scoped(s, Dashboard, did, "Dashboard")
                    if d.case_id != r.case_id:
                        raise AppError("DASHBOARD_OTHER_CASE", "報告只能引用同一案件的 Dashboard。")
            r.sections = checked
        r.revision += 1
        r.status = "draft"  # edited after the last render
        r.updated_at = utcnow()
        return report_dict(r)


def _validate_sections(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    known = {k: t for k, t, _ in SECTIONS}
    by_key = {x.get("key"): x for x in sections}
    unknown = set(by_key) - set(known)
    if unknown:
        raise AppError("UNKNOWN_SECTION", f"Unknown section: {', '.join(sorted(map(str, unknown)))}")
    out = []
    for i, (k, t, _) in enumerate(SECTIONS):
        x = by_key.get(k, {})
        visible = bool(x.get("visible", k != "dashboards"))
        if k in REQUIRED and not visible:
            raise AppError("REPORT_SECTION_REQUIRED", f"「{t}」不能隱藏：報告必須說明風險、限制與重現方式。")
        ev = x.get("evidence_ids")
        dashboards = x.get("dashboard_ids") or []
        out.append({"key": k, "title": str(x.get("title") or t)[:200], "visible": visible,
                    "position": int(x.get("position", i)), "text": str(x.get("text") or "")[:20_000],
                    "evidence_ids": None if ev is None else [str(e) for e in ev][:100],
                    "dashboard_ids": list(dict.fromkeys(str(d) for d in dashboards))[:20] if k == "dashboards" else []})
    ordered = sorted(out, key=lambda x: x["position"])
    for position, item in enumerate(ordered):
        item["position"] = position
    return ordered


def delete_report(rid: str) -> dict[str, Any]:
    with session_scope() as s:
        r = get_scoped(s, Report, rid, "Report")
        if r.locked_at:
            raise AppError("REPORT_LOCKED", "正式發布的報告已鎖定；請先解除鎖定再刪除。", status_code=409)
        s.delete(r)
    return {"deleted": rid}


def create_template(name: str, description: str, sections: list[dict[str, Any]]) -> dict[str, Any]:
    tid = new_id("rptpl")
    checked = _validate_sections(sections)
    # Templates retain structure and prose, never case-specific evidence/dashboard identifiers.
    checked = [{**sec, "evidence_ids": None, "dashboard_ids": []} for sec in checked]
    with session_scope() as s:
        s.add(ReportTemplate(id=tid, workspace_id=current_workspace_id(), name=name.strip()[:200] or "未命名範本",
                             description=description[:2000], sections=checked, created_by=current_user_id()))
    return next(x for x in list_templates() if x["id"] == tid)


def delete_template(template_id: str) -> dict[str, Any]:
    with session_scope() as s:
        template = get_scoped(s, ReportTemplate, template_id, "ReportTemplate")
        s.delete(template)
    return {"deleted": template_id}


# ---------------------------------------------------------------- rendering
def esc(x: Any) -> str:
    return html.escape("" if x is None else str(x))


def md(text: str) -> str:
    """Tiny, safe Markdown subset: paragraphs, '-' lists, **bold**, `code`. Everything is escaped first."""
    out, items = [], []
    for block in re.split(r"\n\s*\n", (text or "").strip()):
        lines = block.splitlines()
        if lines and all(re.match(r"\s*[-*]\s+", ln) for ln in lines):
            items = [re.sub(r"^\s*[-*]\s+", "", ln) for ln in lines]
            out.append("<ul>" + "".join(f"<li>{_inline(i)}</li>" for i in items) + "</ul>")
        elif block.strip():
            out.append("<p>" + "<br>".join(_inline(ln) for ln in lines) + "</p>")
    return "\n".join(out)


def _inline(s: str) -> str:
    s = esc(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    return re.sub(r"`(.+?)`", r"<code>\1</code>", s)


def _fmt(v: Any, digits: int = 4) -> str:
    if isinstance(v, float):
        if v != v:
            return "—"
        if abs(v) < 1e-3 and v != 0:
            return f"{v:.2e}"
        return f"{v:,.{digits}f}".rstrip("0").rstrip(".") if abs(v) < 1e6 else f"{v:,.0f}"
    if isinstance(v, dict):
        return "；".join(f"{k}={_fmt(x)}" for k, x in v.items() if not isinstance(x, (dict, list)))
    if isinstance(v, list):
        return "、".join(_fmt(x) for x in v[:10])
    return esc(v if v is not None else "—")


SHORT_COLS = {"狀態", "嚴重度", "面向", "處理", "證據數", "版本", "影響列數", "列 × 欄", "seed", "結果"}


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    """Short label columns never wrap one character per line (they get class="nw" and a minimum width)."""
    cls = [' class="nw"' if h in SHORT_COLS else "" for h in headers]
    th = "".join(f"<th{c}>{esc(h)}</th>" for h, c in zip(headers, cls, strict=True))
    trs = "".join("<tr>" + "".join(f"<td{cls[i] if i < len(cls) else ''}>{_fmt(c) if not isinstance(c, str) else esc(c)}</td>" for i, c in enumerate(r)) + "</tr>" for r in rows)
    return f'<div class="tbl"><table><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table></div>'


def _chart(spec: dict[str, Any] | None, cid: str) -> str:
    if not spec:
        return '<p class="muted">（圖表太大，報告中只保留標題；請到原始結果查看。）</p>'
    from ..core.palette import remap

    return f'<div class="chart" id="{esc(cid)}" data-spec="{esc(json.dumps(remap(spec, "light"), default=str))}"></div>'


def _snapshot_html(e: dict[str, Any], charts: dict[str, dict[str, Any]]) -> str:
    sn = e.get("snapshot") or {}
    k = sn.get("kind")
    if k == "chart":
        return _chart(sn.get("spec"), f"c_{e['id']}")
    if k == "statistics":
        rows = [["方法", sn.get("method")], ["變數", _fmt(sn.get("variables"))], ["樣本數", _fmt(sn.get("sample_size"))],
                ["檢定統計量", _fmt(sn.get("test_statistic"))], ["p 值", _fmt(sn.get("p_value"))],
                ["效果量", _fmt(sn.get("effect_size"))], ["信賴區間", _fmt(sn.get("confidence_interval"))]]
        body = _table(["項目", "值"], rows)
        ass = sn.get("assumptions") or []
        if ass:
            body += _table(["假設檢查", "結果", "說明"], [[a.get("name"), "通過" if a.get("passed") else "未通過" if a.get("passed") is False else "提醒", a.get("detail")] for a in ass])
        for alt in sn.get("alternatives") or []:
            body += f'<p class="muted">穩健性檢查：{esc(alt.get("name") or alt.get("method"))}，p = {_fmt(alt.get("p_value"))}</p>'
        ph = sn.get("post_hoc")
        if ph:
            body += f"<h5>事後比較（{esc(ph.get('adjustment'))}）</h5>"
            body += (_table(["比較", "差異", "校正後 p"], [[f"{x['a']} vs {x['b']}", x.get("diff", x.get("z")), x.get("p_adj")] for x in ph.get("pairs") or []])
                     if ph.get("run") else f'<p class="muted">{esc(ph.get("skipped_reason"))}</p>')
        coefs = sn.get("coefficients") or []
        if coefs:
            if "odds_ratio" in coefs[0]:
                body += _table(["項目", "勝算比", "p", "CI"], [[c["term"], c.get("odds_ratio"), c.get("p_value"), f"[{_fmt(c.get('or_lower'))}, {_fmt(c.get('or_upper'))}]"] for c in coefs])
            else:
                body += _table(["項目", "係數", "SE", "p", "CI"], [[c["term"], c.get("coef"), c.get("std_err"), c.get("p_value"), f"[{_fmt(c.get('ci_lower'))}, {_fmt(c.get('ci_upper'))}]"] for c in coefs])
        if sn.get("missing_handling"):
            body += f'<p class="muted">缺值處理：{esc(sn["missing_handling"].get("note"))}{"｜" + esc(sn.get("formula")) if sn.get("formula") else ""}</p>'
        for cid in (sn.get("chart_ids") or [])[:2]:
            ch = charts.get(cid)
            if ch:
                body += f"<h5>{esc(ch.get('title'))}</h5>" + _chart(ch.get("spec"), f"c_{e['id']}_{cid}")
        if sn.get("interpretation"):
            body += f"<p>{esc(sn['interpretation'])}</p>"
        return body
    if k == "experiment":
        val, base, test = sn.get("validation") or {}, sn.get("baseline") or {}, sn.get("test") or {}
        keys = [x for x in val if isinstance(val.get(x), (int, float))][:8]
        body = _table(["指標", "驗證集", "基準", "最終測試集"], [[m, val.get(m), base.get(m) if isinstance(base, dict) else None, test.get(m)] for m in keys])
        body += f'<p class="muted">模型 {esc(sn.get("model_id"))}｜目標 {esc(sn.get("target"))}｜主要指標 {esc(sn.get("primary_metric"))}｜切分 {esc((sn.get("split") or {}).get("strategy"))}｜seed {esc(sn.get("seed"))}</p>'
        for w in sn.get("warnings") or []:
            body += f'<p class="warn">⚠ {esc(w.get("message"))}</p>'
        for cid in (sn.get("chart_ids") or [])[:2]:
            ch = charts.get(cid)
            if ch:
                body += f"<h5>{esc(ch.get('title'))}</h5>" + _chart(ch.get("spec"), f"c_{e['id']}_{cid}")
        return body
    if k == "sql":
        body = f"<pre>{esc(sn.get('sql'))}</pre>"
        res = sn.get("result")
        if res:
            body += _table(res["columns"], res["rows"])
            if res.get("total_rows", 0) > len(res["rows"]):
                body += f'<p class="muted">只顯示前 {len(res["rows"])} 列，共 {res["total_rows"]} 列。</p>'
        return body
    if k == "python":
        return f"<details><summary>程式碼</summary><pre>{esc(sn.get('code'))}</pre></details><pre>{esc(sn.get('stdout'))}</pre>"
    if k == "profile":
        return (f"<p>{_fmt(sn.get('rows'))} 列 × {_fmt(sn.get('columns'))} 欄，缺值比例 {_fmt((sn.get('missing_rate') or 0) * 100, 2)}%，重複列 {_fmt(sn.get('duplicate_rows'))}。</p>"
                + _table(["檢查", "嚴重度", "欄位", "說明"], [[CHECK_LABEL.get(i["check"], i["check"]), SEV_LABEL.get(i["severity"], i["severity"]), i.get("column") or "—", i.get("message_zh") or i["message"]] for i in sn.get("issues") or []]))
    if k == "eda":
        pairs = sn.get("top_correlations") or []
        return _table(["欄位 A", "欄位 B", "Pearson r", "Spearman ρ"], [[p.get("a"), p.get("b"), p.get("pearson"), p.get("spearman")] for p in pairs]) if pairs else ""
    if k == "risk":
        return f"<p><strong>{esc(SEV_LABEL.get(sn.get('severity'), sn.get('severity')))}</strong>｜{esc(sn.get('why'))}</p><p>建議：{esc(sn.get('recommendation'))}</p>"
    if k == "agent":
        tools = "".join(f"<li>{esc(t.get('tool'))}</li>" for t in sn.get("tools") or [])
        return f"<blockquote>{md(sn.get('answer', ''))}</blockquote><p class='muted'>依據的工具結果：</p><ul>{tools}</ul>"
    if k == "feature_set":
        return f"<p>特徵集 {esc(sn.get('name'))} v{esc(sn.get('version'))}：{esc('、'.join(sn.get('outputs') or []))}</p>"
    return ""


def _evidence_html(e: dict[str, Any], charts: dict[str, dict[str, Any]]) -> str:
    stance = e.get("stance", "contextual")
    lim = e.get("limitations") or []
    vs = {"current": "目前版本", "older_version": "舊版本", "missing": "版本已不存在"}.get(e.get("version_status") or "", "")
    src_note = '<span class="warn">來源已刪除，以下為加入時的快照</span>' if e.get("source_status") == "deleted" else ""
    return f"""<article class="ev" id="{esc(e['id'])}">
<header><span class="badge {esc(stance)}">{esc(STANCE_LABEL.get(stance, stance))}</span><h4>{esc(e['title'])}</h4></header>
{f'<p class="claim">主張：{esc(e["claim"])}</p>' if e.get("claim") else ''}
{_snapshot_html(e, charts)}
{f'<div class="interp">{md(e["interpretation"])}</div>' if e.get("interpretation") else ''}
<p class="lim">限制：{esc('；'.join(lim)) if lim else '未填'}</p>
<p class="src">來源：{esc(e['source_type'])} <code>{esc(e['source_id'])}</code>{f'｜資料版本 v{esc(e.get("version_number"))}（{esc(vs)}）' if e.get('version_number') else ''}｜{src_note}</p>
</article>"""


def _context(rid: str) -> dict[str, Any]:
    with session_scope() as s:
        r = get_scoped(s, Report, rid, "Report")
        c = s.get(Case, r.case_id) if r.case_id else None
        if c is None:
            raise AppError("CASE_REQUIRED", "這份報告沒有連結案件。")
        ev = [evidence_dict(s, e, c) for e in s.scalars(select(EvidenceItem).where(EvidenceItem.case_id == c.id).order_by(EvidenceItem.position)).all()]
        risks = s.scalars(select(RiskFinding).where(RiskFinding.case_id == c.id)).all()
        risks_d = [{"severity": x.severity, "dimension": x.dimension, "title": x.title, "status": x.status, "check_code": x.check_code,
                    "recommendation": x.recommendation, "resolution": x.resolution} for x in risks]
        ds = s.get(Dataset, c.dataset_id) if c.dataset_id else None
        v = s.get(DatasetVersion, c.active_version_id) if c.active_version_id else None
        exp_ids = [e["source_id"] for e in ev if e["source_type"] == "experiment"]
        exps = [x for x in (s.get(Experiment, i) for i in exp_ids) if x is not None]
        repro_exps = [{"id": x.id, "name": x.name, "model": x.model_id, "seed": (x.repro or {}).get("seed"), "split": ((x.repro or {}).get("split") or {}).get("strategy"),
                       "version": x.dataset_version_id, "env": (x.repro or {}).get("environment"), "test_evaluated_at": (x.repro or {}).get("test_evaluated_at")} for x in exps]
        chart_ids = {cid for e in ev for cid in ((e.get("snapshot") or {}).get("chart_ids") or [])}
        from ..storage.charts import get_charts

        charts = {ch["id"]: ch for ch in get_charts(sorted(chart_ids))} if chart_ids else {}
        lineage = []
        if ds and v:
            versions = {x["id"]: x for x in svc.list_versions(ds.id)}
            cur = versions.get(v.id)
            while cur:
                lineage.append(cur)
                cur = versions.get(cur.get("parent_id")) if cur.get("parent_id") else None
            lineage.reverse()
        return {"report": report_dict(r), "case": get_case(c.id), "evidence": ev, "risks": risks_d, "dataset": ds and {"id": ds.id, "name": ds.name},
                "version": v and {"id": v.id, "number": v.version_number, "label": v.label, "rows": v.row_count, "cols": v.column_count, "fingerprint": v.fingerprint},
                "lineage": lineage, "experiments": repro_exps, "charts": charts}


def _type_key(e: dict[str, Any]) -> str:
    if e["source_type"] == "analysis_run":
        return "analysis_run:stat" if (e.get("snapshot") or {}).get("kind") == "statistics" else "analysis_run:eda"
    return e["source_type"]


def _section_evidence(sec: dict[str, Any], default_types: tuple[str, ...] | None, ev: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if sec.get("evidence_ids") is not None:
        by = {e["id"]: e for e in ev}
        return [by[i] for i in sec["evidence_ids"] if i in by]
    if not default_types:
        return []
    return [e for e in ev if _type_key(e) in default_types]


def _auto(key: str, ctx: dict[str, Any]) -> str:
    c, ev, risks = ctx["case"], ctx["evidence"], ctx["risks"]
    open_r = [r for r in risks if r["status"] == "open"]
    if key == "executive_summary":
        body = md(c["conclusion"]) if c["conclusion"].strip() else '<p class="warn">尚未填寫結論。請在案件頁的「結論」欄位寫下回答調查問題的一段話。</p>'
        counts = {s: sum(1 for e in ev if e["stance"] == s) for s in STANCE_LABEL}
        detail = "、".join(f"{STANCE_LABEL[s]} {n}" for s, n in counts.items() if n)
        ev_txt = f"證據 {len(ev)} 項（{detail}）" if detail else (f"證據 {len(ev)} 項" if ev else "尚未加入證據")
        body += f"<p class='muted'>{ev_txt}；未處理風險 {len(open_r)} 項"
        sev = {k: sum(1 for r in open_r if r["severity"] == k) for k in SEVERITY_ORDER}
        body += "（" + "、".join(f"{SEV_LABEL[k]} {n}" for k, n in sev.items() if n) + "）" if open_r else ""
        return body + "。</p>"
    if key == "question_dataset":
        rows = [["調查問題", c["objective"] or "—"], ["案件類型", c["case_type"]], ["目標欄位", c.get("target_column") or "—"],
                ["關注欄位", "、".join(c.get("focus_columns") or []) or "—"], ["成功條件", c.get("success_criteria") or "—"]]
        if ctx["dataset"] and ctx["version"]:
            v = ctx["version"]
            rows += [["資料集", ctx["dataset"]["name"]], ["資料版本", f"v{v['number']} {v['label']}"], ["大小", f"{v['rows']:,} 列 × {v['cols']} 欄"]]
        return _table(["項目", "內容"], rows)
    if key == "data_quality":
        lin = ctx["lineage"]
        body = ""
        if lin:
            body += "<h4>清理紀錄（原始資料 → 目前版本）</h4>" + _table(
                ["版本", "操作", "參數", "影響列數", "列 × 欄"],
                [[f"v{x['version_number']}", (x.get("operation") or {}).get("method") or x.get("label"),
                  json.dumps((x.get("operation") or {}).get("params") or {}, ensure_ascii=False)[:160],
                  (x.get("operation") or {}).get("affected_rows", "—"), f"{x['row_count']} × {x['column_count']}"] for x in lin])
        dq = [r for r in risks if r["dimension"] == "data_quality"]
        if dq:
            # Counts only: the open items are listed once, in「風險與限制」; handled ones are listed here.
            st = {"open": "未處理", "resolved": "已解決", "dismissed": "已說明保留"}
            grid = [[st[s], *[sum(1 for r in dq if r["status"] == s and r["severity"] == k) for k in SEVERITY_ORDER]] for s in st]
            body += "<h4>資料品質發現（依狀態與嚴重度）</h4>" + _table(["狀態", *[SEV_LABEL[k] for k in SEVERITY_ORDER]], grid)
            done = [r for r in dq if r["status"] != "open"]
            if done:
                body += "<h4>已處理的問題</h4>" + _table(["狀態", "問題", "處理"], [[st.get(r["status"], r["status"]), r["title"], (r.get("resolution") or {}).get("note") or ""] for r in done])
            if any(r["status"] == "open" for r in dq):
                body += '<p class="muted">未處理的問題列在「風險與限制」一節。</p>'
        return body or "<p class='muted'>尚未執行風險掃描。</p>"
    if key == "statistical_findings":
        hyps = c.get("hypotheses") or []
        return _table(["假設", "狀態", "證據數", "備註"], [[h["text"], HYP_LABEL.get(h["status"], h["status"]), len(h.get("evidence_ids") or []), h.get("note") or ""] for h in hyps]) if hyps else ""
    if key == "model_xai":
        if not any(e["source_type"] == "experiment" for e in ev):
            return "<p class='muted'>本案件沒有把模型實驗加入證據。</p>"
        return "<p class='muted'>特徵重要性與 SHAP 描述的是模型行為，不是現實中的因果效果。</p>"
    if key == "risks_limitations":
        body = ""
        if open_r:
            body += "<h4>未處理的風險</h4>" + _table(["嚴重度", "面向", "問題", "建議"], [[SEV_LABEL.get(r["severity"], r["severity"]), DIMENSIONS.get(r["dimension"], r["dimension"]), r["title"], r["recommendation"]]
                                                                         for r in sorted(open_r, key=lambda r: SEVERITY_ORDER.get(r["severity"], 9))])
        else:
            body += "<p>目前沒有未處理的風險發現（這不代表結論一定正確）。</p>"
        dism = [r for r in risks if r["status"] == "dismissed"]
        if dism:
            body += "<h4>決定保留的問題與理由</h4>" + _table(["問題", "理由"], [[r["title"], (r.get("resolution") or {}).get("note", "")] for r in dism])
        lims = list(dict.fromkeys([*(c.get("limitations") or []), *[x for e in ev for x in (e.get("limitations") or [])], *STANDARD_CAVEATS]))
        return body + "<h4>限制</h4><ul>" + "".join(f"<li>{esc(x)}</li>" for x in lims) + "</ul>"
    if key == "reproducibility":
        v = ctx["version"]
        rows = [["報告 ID／修訂", f"{ctx['report']['id']} / r{ctx['report']['revision']}"], ["產生時間（UTC）", utcnow().strftime("%Y-%m-%d %H:%M:%S")],
                ["平台版本", app_version()], ["Python", platform.python_version()], ["範本", ctx["report"]["template_version"]]]
        if v:
            rows += [["資料版本 ID", v["id"]], ["資料指紋", v["fingerprint"]]]
        body = _table(["項目", "值"], rows)
        if ctx["experiments"]:
            body += "<h4>模型實驗</h4>" + _table(["實驗", "模型", "seed", "切分", "資料版本", "環境", "最終測試"],
                                              [[x["name"], x["model"], x["seed"], x["split"], x["version"], _fmt(x["env"] or {}), x["test_evaluated_at"] or "未評估"] for x in ctx["experiments"]])
        src = "".join(f"<li>{esc(e['title'])}：{esc(e['source_type'])} <code>{esc(e['source_id'])}</code>，版本 <code>{esc(e.get('dataset_version_id'))}</code></li>" for e in ev)
        return body + (f"<h4>證據來源</h4><ul>{src}</ul>" if src else "")
    return ""


@lru_cache
def app_version() -> str:
    from ..main import app

    return app.version


CSS = """
:root{--fg:#2b2731;--muted:#675f70;--line:#dcd6e0;--soft:#f5f2f7;--accent:#7a6699;--ok:#3f7a53;--bad:#b0484b;--warn:#9a6420}
@page{size:A4;margin:18mm 16mm 20mm}
*{box-sizing:border-box}body{font-family:"Noto Sans TC","PingFang TC","Microsoft JhengHei",system-ui,sans-serif;color:var(--fg);max-width:980px;margin:0 auto;padding:32px 28px;line-height:1.65;font-size:14.5px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:19px;margin:34px 0 10px;padding-bottom:6px;border-bottom:2px solid var(--line)}h4{font-size:15px;margin:16px 0 6px}h5{margin:10px 0 4px;font-size:13px}
.meta{color:var(--muted);font-size:12.5px}.muted{color:var(--muted);font-size:13px}.warn{color:var(--warn)}
.tbl{overflow-x:auto}table{border-collapse:collapse;width:100%;margin:8px 0;font-size:13px}th,td{border:1px solid var(--line);padding:5px 8px;text-align:left;vertical-align:top}th{background:var(--soft)}th.nw,td.nw{white-space:nowrap;width:1%}thead{display:table-header-group}tr{break-inside:avoid}
pre{background:var(--soft);padding:10px;border-radius:6px;overflow-x:auto;font-size:12.5px;white-space:pre-wrap}code{background:var(--soft);padding:0 3px;border-radius:3px}
.ev{border:1px solid var(--line);border-radius:10px;padding:12px 16px;margin:14px 0;break-inside:avoid}.ev header{display:flex;gap:10px;align-items:center}.ev h4{margin:0}
.badge{font-size:12px;padding:2px 8px;border-radius:99px;background:#eee}.badge.supports{background:#e3efe6;color:var(--ok)}.badge.contradicts{background:#f5e3e3;color:var(--bad)}.badge.inconclusive{background:#f5ecdc;color:var(--warn)}
.claim{font-weight:600}.lim{color:var(--warn);font-size:13px}.src{color:var(--muted);font-size:12px}.chart{width:100%;min-height:340px}blockquote{border-left:3px solid var(--line);margin:8px 0;padding:2px 12px}
.dashboard-block{border:1px solid var(--line);border-radius:10px;padding:14px;margin:14px 0;break-before:auto}.dashboard-block>h3{margin:0 0 4px}.dashboard-grid{display:grid;grid-template-columns:repeat(12,1fr);gap:10px}.dashboard-grid>.ev{margin:0}
.toolbar{position:sticky;top:0;background:#fff;padding:6px 0;text-align:right}.status{border:1px solid var(--line);border-left:4px solid var(--accent);background:var(--soft);padding:8px 12px;margin:12px 0;font-size:13px}.status.bad{border-left-color:var(--warn)}
nav ol a{text-decoration:none;color:var(--accent)}nav ol a:hover{text-decoration:underline}a{color:var(--accent)}
@media(max-width:800px){.dashboard-grid>.ev{grid-column:span 12!important}}
@media print{.toolbar{display:none}body{padding:0;max-width:none;font-size:12.5px}h2{break-after:avoid}.ev{break-inside:avoid}a{color:inherit}.chart{min-height:300px}.dashboard-block{break-before:page}}
"""
CHART_JS = """document.querySelectorAll('.chart').forEach(function(el){try{var s=JSON.parse(el.dataset.spec);var l=Object.assign({},s.layout||{},{autosize:true,margin:{l:50,r:20,t:40,b:50},paper_bgcolor:'rgba(0,0,0,0)',plot_bgcolor:'rgba(0,0,0,0)',font:{family:'Noto Sans TC,PingFang TC,sans-serif',color:'#4a4452',size:11}});delete l.template;
['xaxis','yaxis'].forEach(function(k){l[k]=Object.assign({gridcolor:'#e6e1ea',zerolinecolor:'#cfc8d6',linecolor:'#dcd6e0'},(s.layout||{})[k]||{})});
if(window.Plotly){Plotly.newPlot(el,s.data||[],l,{displaylogo:false,responsive:true,staticPlot:false})}else{el.innerHTML='<p class="muted">（無法載入圖表程式庫）</p>'}}catch(e){el.innerHTML='<p class="muted">（圖表無法顯示）</p>'}});"""


def _status_banner(ctx: dict[str, Any]) -> str:
    v = ctx["version"]
    open_r = [r for r in ctx["risks"] if r["status"] == "open"]
    worst = [r for r in open_r if r["severity"] in ("blocked", "error")]
    ver = f"資料版本 v{v['number']} {esc(v['label'])}" if v else "未指定資料版本"
    if not open_r:
        return f'<p class="status">{ver}｜沒有未處理的風險。</p>'
    cls = "status bad" if worst else "status"
    sev = "、".join(f"{SEV_LABEL[k]} {n}" for k in SEVERITY_ORDER if (n := sum(1 for r in open_r if r["severity"] == k)))
    tail = "結論可能受到影響，請先處理錯誤級問題。" if worst else "詳見「風險與限制」。"
    return f'<p class="{cls}">{ver}｜未處理風險 {len(open_r)} 項（{sev}）。{tail}</p>'


def render_html(rid: str, inline_plotly: bool, *, context: dict[str, Any] | None = None,
                dashboard_snapshots: dict[str, dict[str, Any]] | None = None) -> str:
    ctx = context or _context(rid)
    rep, case = ctx["report"], ctx["case"]
    parts = []
    toc = []
    defaults = {k: t for k, _, t in SECTIONS}
    n = 0
    for sec in rep["sections"]:
        if not sec["visible"]:
            continue
        n += 1
        evs = _section_evidence(sec, defaults.get(sec["key"]), ctx["evidence"])
        dashboard_body = ""
        if sec["key"] == "dashboards":
            from .dashboards import report_fragment, report_fragment_snapshot

            dashboard_body = "".join(report_fragment_snapshot(dashboard_snapshots[did])
                                     if dashboard_snapshots and did in dashboard_snapshots else report_fragment(did, rep["case_id"])
                                     for did in sec.get("dashboard_ids") or [])
            if not dashboard_body:
                dashboard_body = '<p class="muted">這份報告尚未加入 Dashboard。</p>'
        body = ((md(sec["text"]) if sec.get("text") else "") + dashboard_body + _auto(sec["key"], ctx)
                + "".join(_evidence_html(e, ctx["charts"]) for e in evs))
        toc.append(f'<li><a href="#s_{sec["key"]}">{esc(sec["title"])}</a></li>')
        parts.append(f'<section id="s_{sec["key"]}"><h2>{n}. {esc(sec["title"])}</h2>{body}</section>')
    has_chart = 'class="chart"' in "".join(parts)
    if not has_chart:
        js = ""
    elif inline_plotly:
        from plotly.offline import get_plotlyjs

        js = f"<script>{get_plotlyjs()}</script><script>{CHART_JS}</script>"
    else:
        js = f'<script src="/api/v1/assets/plotly.min.js"></script><script>{CHART_JS}</script>'
    return f"""<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(rep['title'])}</title><style>{CSS}</style></head><body>
<div class="toolbar"><button onclick="window.print()">列印／存成 PDF</button></div>
<h1>{esc(rep['title'])}</h1>
<p class="meta">案件：{esc(case['title'])}｜報告 {esc(rep['id'])} r{rep['revision']}｜AI Data Detective {esc(app_version())}</p>
{_status_banner(ctx)}
<nav><ol>{''.join(toc)}</ol></nav>
{''.join(parts)}
<p class="meta">本報告的數字由 AI Data Detective 的分析工具計算；圖表與表格為加入證據時的快照。</p>
{js}</body></html>"""


def render_report(rid: str) -> dict[str, Any]:
    page = render_html(rid, inline_plotly=True)
    with session_scope() as s:
        r = get_scoped(s, Report, rid, "Report")
        if r.locked_at:
            raise AppError("REPORT_LOCKED", "正式發布的報告已鎖定，不能覆寫其產物。", status_code=409)
        key = artifact_key("reports", f"{rid}-r{r.revision}", "html", workspace_id=r.workspace_id)
        ref = get_artifact_store().put(page.encode("utf-8"), key, "text/html; charset=utf-8")
        r.artifact, r.status, r.rendered_at, r.updated_at = ref.to_dict(), "rendered", utcnow(), utcnow()
        case_id = r.case_id
    if case_id:
        touch(case_id)
    return get_report(rid)


def rendered_html(rid: str) -> tuple[bytes, str]:
    with session_scope() as s:
        r = get_scoped(s, Report, rid, "Report")
        if not r.artifact:
            raise not_found("RenderedReport", rid)
        key, title = r.artifact["key"], r.title
    with get_artifact_store().get(key) as f:
        return f.read(), title


# ---------------------------------------------------------------- formal delivery
def completeness(rid: str) -> dict[str, Any]:
    ctx = _context(rid)
    case, evidence, risks = ctx["case"], ctx["evidence"], ctx["risks"]
    issues: list[dict[str, Any]] = []

    def issue(code: str, message: str, level: str = "error") -> None:
        issues.append({"code": code, "message": message, "level": level})

    if not str(case.get("conclusion") or "").strip():
        issue("CONCLUSION_MISSING", "案件尚未填寫結論。")
    if not evidence:
        issue("EVIDENCE_MISSING", "報告至少需要一項可追溯證據。")
    defaults = {k: t for k, _, t in SECTIONS}
    visible_evidence = {e["id"] for sec in ctx["report"]["sections"] if sec["visible"]
                        for e in _section_evidence(sec, defaults.get(sec["key"]), evidence)}
    if evidence and not visible_evidence:
        issue("EVIDENCE_NOT_INCLUDED", "目前範本沒有顯示任何證據，請在可見章節中選入至少一項證據。")
    included = [e for e in evidence if e["id"] in visible_evidence]
    stale = [e for e in included if e.get("stale")]
    if stale:
        issue("EVIDENCE_STALE", f"報告內有 {len(stale)} 項證據不是目前資料版本，請先更新或移除。")
    deleted = [e for e in included if e.get("source_status") == "deleted"]
    if deleted:
        issue("EVIDENCE_SOURCE_DELETED", f"報告內有 {len(deleted)} 項證據的原始來源已刪除；快照仍保留。", "warning")
    severe = [r for r in risks if r["status"] == "open" and r["severity"] in ("blocked", "error")]
    if severe:
        issue("SEVERE_RISKS_OPEN", f"仍有 {len(severe)} 項錯誤或阻擋級風險未處理。")
    visible = [s for s in ctx["report"]["sections"] if s["visible"]]
    if len(visible) < len(REQUIRED):
        issue("REPORT_SECTIONS_EMPTY", "報告沒有足夠的可見章節。")
    return {"ready": not any(x["level"] == "error" for x in issues), "issues": issues,
            "checked_at": utcnow().isoformat(), "summary": {"evidence": len(evidence), "stale_evidence": len(stale),
                                                               "visible_evidence": len(visible_evidence),
                                                               "open_severe_risks": len(severe), "visible_sections": len(visible)}}


def publish_report(rid: str, revision: int, lock: bool = True) -> dict[str, Any]:
    check = completeness(rid)
    if not check["ready"]:
        raise AppError("REPORT_NOT_READY", "發布前完整性檢查未通過。", status_code=409, details=check)
    with session_scope() as s:
        report = get_scoped(s, Report, rid, "Report")
        if report.locked_at:
            raise AppError("REPORT_LOCKED", "這份報告已正式發布並鎖定。", status_code=409)
        if report.revision != revision:
            raise AppError("REVISION_CONFLICT", "報告已被修改，請重新載入後再發布。", status_code=409,
                           details={"current_revision": report.revision})
        if s.scalars(select(ReportRevision).where(ReportRevision.report_id == rid,
                                                  ReportRevision.revision == revision)).first():
            raise AppError("REPORT_REVISION_EXISTS", "這個報告修訂已經發布。", status_code=409)
        workspace_id = report.workspace_id
    ctx = _context(rid)
    from .dashboards import get as get_dashboard

    dashboard_ids = list(dict.fromkeys(did for sec in ctx["report"]["sections"] for did in (sec.get("dashboard_ids") or [])))
    frozen_dashboards = {did: get_dashboard(did) for did in dashboard_ids}
    page = render_html(rid, inline_plotly=True, context=ctx, dashboard_snapshots=frozen_dashboards)
    html_bytes = page.encode("utf-8")
    from .pdf_renderer import render_pdf

    pdf_bytes = render_pdf(page)
    store = get_artifact_store()
    html_ref = store.put(html_bytes, artifact_key("reports", f"{rid}-r{revision}-formal", "html", workspace_id),
                         "text/html; charset=utf-8")
    pdf_ref = store.put(pdf_bytes, artifact_key("reports", f"{rid}-r{revision}", "pdf", workspace_id), "application/pdf")
    digest = "sha256:" + hashlib.sha256(html_bytes + pdf_bytes).hexdigest()
    snapshot = to_jsonable({"context": ctx, "dashboards": frozen_dashboards, "published_at": utcnow().isoformat()})
    with session_scope() as s:
        report = get_scoped(s, Report, rid, "Report")
        rr = ReportRevision(id=new_id("repr"), report_id=rid, revision=revision, snapshot=snapshot,
                            completeness=check, html_artifact=html_ref.to_dict(), pdf_artifact=pdf_ref.to_dict(),
                            checksum=digest, created_by=current_user_id())
        s.add(rr)
        report.artifact = html_ref.to_dict()
        report.rendered_at = utcnow()
        report.published_revision = revision
        report.status = "locked" if lock else "published"
        if lock:
            report.locked_at, report.locked_by = utcnow(), current_user_id()
        report.updated_at = utcnow()
        case_id = report.case_id
        s.flush()
        delivery = revision_dict(rr)
    if case_id:
        touch(case_id)
    return {"report": get_report(rid), "delivery": delivery, "completeness": check}


def revision_dict(r: ReportRevision) -> dict[str, Any]:
    return {"id": r.id, "report_id": r.report_id, "revision": r.revision, "completeness": r.completeness,
            "html_artifact": r.html_artifact, "pdf_artifact": r.pdf_artifact, "checksum": r.checksum,
            "created_by": r.created_by, "created_at": r.created_at.isoformat()}


def revisions(rid: str) -> list[dict[str, Any]]:
    with session_scope() as s:
        get_scoped(s, Report, rid, "Report")
        rows = s.scalars(select(ReportRevision).where(ReportRevision.report_id == rid)
                         .order_by(ReportRevision.revision.desc())).all()
        return [revision_dict(x) for x in rows]


def unlock_report(rid: str) -> dict[str, Any]:
    with session_scope() as s:
        report = get_scoped(s, Report, rid, "Report")
        if not report.locked_at:
            raise AppError("REPORT_NOT_LOCKED", "這份報告目前沒有鎖定。", status_code=409)
        report.locked_at = report.locked_by = None
        report.status = "draft"
        report.revision += 1
        report.updated_at = utcnow()
    return get_report(rid)


def revision_artifact(rid: str, revision: int, kind: str) -> tuple[bytes, str]:
    if kind not in ("html", "pdf"):
        raise AppError("INVALID_ARTIFACT_KIND", "kind must be html or pdf")
    with session_scope() as s:
        get_scoped(s, Report, rid, "Report")
        row = s.scalars(select(ReportRevision).where(ReportRevision.report_id == rid,
                                                     ReportRevision.revision == revision)).first()
        if row is None:
            raise not_found("ReportRevision", f"{rid}:r{revision}")
        ref = row.html_artifact if kind == "html" else row.pdf_artifact
    with get_artifact_store().get(ref["key"]) as stream:
        return stream.read(), ref.get("content_type") or ("application/pdf" if kind == "pdf" else "text/html")
