"""job contract and script workspace

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-17 04:57:52.125168
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import app.storage.db

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('jobs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('workspace_id', sa.String(length=40), server_default='ws_default', nullable=False))
        batch_op.add_column(sa.Column('requested_by', sa.String(length=80), server_default='local', nullable=False))
        batch_op.add_column(sa.Column('stage', sa.String(length=80), nullable=True))
        batch_op.add_column(sa.Column('result_refs', sa.JSON(), server_default='[]', nullable=False))
        batch_op.add_column(sa.Column('error_code', sa.String(length=60), nullable=True))
        batch_op.add_column(sa.Column('retry_count', sa.Integer(), server_default='0', nullable=False))
        batch_op.add_column(sa.Column('max_retries', sa.Integer(), server_default='0', nullable=False))
        batch_op.add_column(sa.Column('cancel_requested', sa.Integer(), server_default='0', nullable=False))
        batch_op.add_column(sa.Column('resource_usage', sa.JSON(), server_default='{}', nullable=False))
        batch_op.add_column(sa.Column('heartbeat_at', app.storage.db.UTCDateTime(timezone=True), nullable=True))
        batch_op.create_index(batch_op.f('ix_jobs_workspace_id'), ['workspace_id'], unique=False)

    with op.batch_alter_table('python_scripts', schema=None) as batch_op:
        batch_op.add_column(sa.Column('workspace_id', sa.String(length=40), server_default='ws_default', nullable=False))
        batch_op.create_index(batch_op.f('ix_python_scripts_workspace_id'), ['workspace_id'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('python_scripts', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_python_scripts_workspace_id'))
        batch_op.drop_column('workspace_id')

    with op.batch_alter_table('jobs', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_jobs_workspace_id'))
        batch_op.drop_column('heartbeat_at')
        batch_op.drop_column('resource_usage')
        batch_op.drop_column('cancel_requested')
        batch_op.drop_column('max_retries')
        batch_op.drop_column('retry_count')
        batch_op.drop_column('error_code')
        batch_op.drop_column('result_refs')
        batch_op.drop_column('stage')
        batch_op.drop_column('requested_by')
        batch_op.drop_column('workspace_id')

