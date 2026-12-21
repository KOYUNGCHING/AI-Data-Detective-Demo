"""P0-FR-001: Alembic is the only schema entry point."""
from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text

from app.storage.migrate import BASELINE, LegacySchemaError, alembic_config, current_revision, head_revision, upgrade_to_head


def _engine(path: Path):  # type: ignore[no-untyped-def]
    return create_engine(f"sqlite:///{path}")


def test_empty_db_upgrades_to_head_and_downgrades(tmp_path: Path) -> None:
    eng = _engine(tmp_path / "m.db")
    assert upgrade_to_head(eng) == head_revision()
    tables = set(inspect(eng).get_table_names())
    assert {"datasets", "jobs", "alembic_version"} <= tables
    cfg = alembic_config()
    with eng.begin() as c:
        cfg.attributes["connection"] = c
        command.downgrade(cfg, "base")
    assert set(inspect(eng).get_table_names()) <= {"alembic_version"}
    assert upgrade_to_head(eng) == head_revision()  # and back up again


def test_legacy_v04_database_is_backed_up_stamped_and_upgraded(tmp_path: Path) -> None:
    db = tmp_path / "metadata.db"
    eng = _engine(db)
    cfg = alembic_config()
    with eng.begin() as c:  # build exactly the v0.4 schema, then make it look like create_all made it
        cfg.attributes["connection"] = c
        command.upgrade(cfg, BASELINE)
        c.execute(text("DROP TABLE alembic_version"))
        c.execute(text("INSERT INTO workspaces (id, name, owner_id, settings, created_at) VALUES ('ws_default', 'W', 'local', '{}', '2026-01-01')"))
    assert current_revision(eng) is None
    assert upgrade_to_head(eng) == head_revision()
    assert list(tmp_path.glob("metadata.backup-*.db")), "a backup must be written before touching a legacy DB"
    cols = {c["name"] for c in inspect(eng).get_columns("jobs")}
    assert {"workspace_id", "cancel_requested", "result_refs", "error_code"} <= cols
    with eng.connect() as c:  # existing rows survive
        assert c.execute(text("SELECT name FROM workspaces")).scalar() == "W"


def test_partial_legacy_database_is_refused(tmp_path: Path) -> None:
    eng = _engine(tmp_path / "old.db")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE datasets (id TEXT PRIMARY KEY)"))
    with pytest.raises(LegacySchemaError):
        upgrade_to_head(eng)
