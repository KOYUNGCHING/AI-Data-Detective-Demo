"""Chart registry: every chart has a stable ID and points to its source artifact & dataset version."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select

from ..core.errors import not_found
from ..core.responses import new_id
from ..data_engine.utils import to_jsonable
from .db import Chart, session_scope
from .scope import in_scope


def chart_dict(c: Chart) -> dict[str, Any]:
    return {
        "id": c.id,
        "title": c.title,
        "source_kind": c.source_kind,
        "source_artifact_id": c.source_artifact_id,
        "dataset_version_id": c.dataset_version_id,
        "created_at": c.created_at.isoformat(),
        "spec": c.spec,
    }


def save_charts(source_kind: str, source_id: str, version_id: str | None, charts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    saved = []
    with session_scope() as s:
        for ch in charts:
            c = Chart(
                id=new_id("ch"), source_kind=source_kind, source_artifact_id=source_id, dataset_version_id=version_id,
                title=ch.get("title", "")[:300], spec=to_jsonable(ch["spec"]),
            )
            s.add(c)
            s.flush()
            item = chart_dict(c)
            item["kind"] = ch.get("kind")
            item["columns"] = ch.get("columns", [])
            saved.append(item)
    return saved


def get_chart(chart_id: str) -> dict[str, Any]:
    with session_scope() as s:
        c = s.get(Chart, chart_id)
        if c is None or (c.dataset_version_id and not in_scope(s, c)):
            raise not_found("Chart", chart_id)
        return chart_dict(c)


def get_charts(ids: list[str]) -> list[dict[str, Any]]:
    if not ids:
        return []
    with session_scope() as s:
        rows = {c.id: c for c in s.scalars(select(Chart).where(Chart.id.in_(ids))).all()
                if not c.dataset_version_id or in_scope(s, c)}
        return [chart_dict(rows[i]) for i in ids if i in rows]
