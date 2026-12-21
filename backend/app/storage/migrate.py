"""Apply Alembic migrations at startup (P0-FR-001).

Three cases:
* empty database            → `upgrade head` builds the whole schema;
* database already managed  → `upgrade head` applies whatever is new;
* legacy database (v0.4, created by `create_all`, no `alembic_version` table)
                            → back the file up, stamp it as the baseline (0001), then upgrade.
"""
from __future__ import annotations

import logging
import shutil
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect

log = logging.getLogger("add.migrate")

BASELINE = "0001"
BASELINE_TABLES = {
    "workspaces", "datasets", "dataset_versions", "cleaning_operations", "analysis_runs", "charts", "queries",
    "python_runs", "python_scripts", "conversations", "conversation_messages", "agent_runs", "agent_events",
    "agent_tool_calls", "agent_llm_calls", "experiments", "feature_sets", "jobs",
}


class LegacySchemaError(RuntimeError):
    pass


def alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).with_name("migrations")))
    return cfg


def head_revision() -> str:
    return ScriptDirectory.from_config(alembic_config()).get_current_head() or BASELINE


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as c:
        return MigrationContext.configure(c).get_current_revision()


def backup_sqlite(engine: Engine) -> Path | None:
    db = engine.url.database
    if engine.url.get_backend_name() != "sqlite" or not db or db == ":memory:":
        return None
    src = Path(db)
    if not src.exists():
        return None
    dst = src.with_name(f"{src.stem}.backup-{datetime.now(UTC):%Y%m%d-%H%M%S}{src.suffix}")
    shutil.copy2(src, dst)
    return dst


def upgrade_to_head(engine: Engine) -> str:
    tables = set(inspect(engine).get_table_names())
    cfg = alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        if tables and "alembic_version" not in tables:
            missing = BASELINE_TABLES - tables
            if missing:
                raise LegacySchemaError(
                    "This metadata database predates v0.4 and is missing tables "
                    f"{sorted(missing)}. Move it aside (it is only metadata; files stay) and restart.")
            backup = backup_sqlite(engine)
            log.warning("legacy database detected — backup at %s, stamping baseline %s", backup, BASELINE)
            command.stamp(cfg, BASELINE)
        command.upgrade(cfg, "head")
    return current_revision(engine) or ""
