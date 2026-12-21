"""delivery lineage evidence refresh

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-20
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import app.storage.db

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evidence_revisions",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("evidence_id", sa.String(length=40), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("source_type", sa.String(length=30), nullable=False),
        sa.Column("source_id", sa.String(length=40), nullable=False),
        sa.Column("dataset_version_id", sa.String(length=40), nullable=True),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("change_summary", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(length=80), nullable=False),
        sa.Column("created_at", app.storage.db.UTCDateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["evidence_id"], ["evidence_items.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("evidence_id", "revision", name="uq_evidence_revision"),
    )
    with op.batch_alter_table("evidence_revisions") as batch_op:
        batch_op.create_index(batch_op.f("ix_evidence_revisions_evidence_id"), ["evidence_id"], unique=False)

    op.create_table(
        "report_templates",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("workspace_id", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("sections", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(length=80), nullable=False),
        sa.Column("created_at", app.storage.db.UTCDateTime(timezone=True), nullable=False),
        sa.Column("updated_at", app.storage.db.UTCDateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("report_templates") as batch_op:
        batch_op.create_index(batch_op.f("ix_report_templates_workspace_id"), ["workspace_id"], unique=False)

    op.create_table(
        "report_revisions",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("report_id", sa.String(length=40), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("completeness", sa.JSON(), nullable=False),
        sa.Column("html_artifact", sa.JSON(), nullable=False),
        sa.Column("pdf_artifact", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(length=80), nullable=False),
        sa.Column("created_by", sa.String(length=80), nullable=False),
        sa.Column("created_at", app.storage.db.UTCDateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["report_id"], ["reports.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("report_id", "revision", name="uq_report_revision"),
    )
    with op.batch_alter_table("report_revisions") as batch_op:
        batch_op.create_index(batch_op.f("ix_report_revisions_report_id"), ["report_id"], unique=False)

    with op.batch_alter_table("reports") as batch_op:
        batch_op.alter_column("template_version", existing_type=sa.String(length=20), type_=sa.String(length=80), existing_nullable=False)
        batch_op.add_column(sa.Column("published_revision", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("locked_at", app.storage.db.UTCDateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("locked_by", sa.String(length=80), nullable=True))

    with op.batch_alter_table("workflow_runs") as batch_op:
        batch_op.add_column(sa.Column("retry_of_run_id", sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column("start_step", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("stopped_at", app.storage.db.UTCDateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("workflow_runs") as batch_op:
        batch_op.drop_column("stopped_at")
        batch_op.drop_column("start_step")
        batch_op.drop_column("retry_of_run_id")
    with op.batch_alter_table("reports") as batch_op:
        batch_op.drop_column("locked_by")
        batch_op.drop_column("locked_at")
        batch_op.drop_column("published_revision")
        batch_op.alter_column("template_version", existing_type=sa.String(length=80), type_=sa.String(length=20), existing_nullable=False)
    with op.batch_alter_table("report_revisions") as batch_op:
        batch_op.drop_index(batch_op.f("ix_report_revisions_report_id"))
    op.drop_table("report_revisions")
    with op.batch_alter_table("report_templates") as batch_op:
        batch_op.drop_index(batch_op.f("ix_report_templates_workspace_id"))
    op.drop_table("report_templates")
    with op.batch_alter_table("evidence_revisions") as batch_op:
        batch_op.drop_index(batch_op.f("ix_evidence_revisions_evidence_id"))
    op.drop_table("evidence_revisions")
