"""automl studies trials explanations

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17 05:27:33.306213
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import app.storage.db

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('automl_studies',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('workspace_id', sa.String(length=40), nullable=False),
    sa.Column('dataset_id', sa.String(length=40), nullable=False),
    sa.Column('dataset_version_id', sa.String(length=40), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('plan', sa.JSON(), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('job_id', sa.String(length=40), nullable=True),
    sa.Column('best_trial_id', sa.String(length=40), nullable=True),
    sa.Column('promoted_experiment_id', sa.String(length=40), nullable=True),
    sa.Column('summary', sa.JSON(), nullable=False),
    sa.Column('closed_at', app.storage.db.UTCDateTime(timezone=True), nullable=True),
    sa.Column('created_by', sa.String(length=80), nullable=False),
    sa.Column('created_at', app.storage.db.UTCDateTime(timezone=True), nullable=False),
    sa.Column('updated_at', app.storage.db.UTCDateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('automl_studies', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_automl_studies_workspace_id'), ['workspace_id'], unique=False)

    op.create_table('explanations',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('experiment_id', sa.String(length=40), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('config', sa.JSON(), nullable=False),
    sa.Column('meta', sa.JSON(), nullable=False),
    sa.Column('artifact', sa.JSON(), nullable=True),
    sa.Column('job_id', sa.String(length=40), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('created_at', app.storage.db.UTCDateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('explanations', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_explanations_experiment_id'), ['experiment_id'], unique=False)

    op.create_table('automl_trials',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('study_id', sa.String(length=40), nullable=False),
    sa.Column('number', sa.Integer(), nullable=False),
    sa.Column('model_id', sa.String(length=60), nullable=False),
    sa.Column('params', sa.JSON(), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('value', sa.Float(), nullable=True),
    sa.Column('value_std', sa.Float(), nullable=True),
    sa.Column('fold_values', sa.JSON(), nullable=False),
    sa.Column('metrics', sa.JSON(), nullable=False),
    sa.Column('duration_s', sa.Float(), nullable=False),
    sa.Column('failure_reason', sa.Text(), nullable=True),
    sa.Column('experiment_id', sa.String(length=40), nullable=True),
    sa.Column('created_at', app.storage.db.UTCDateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['study_id'], ['automl_studies.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('automl_trials', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_automl_trials_study_id'), ['study_id'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('automl_trials', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_automl_trials_study_id'))

    op.drop_table('automl_trials')
    with op.batch_alter_table('explanations', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_explanations_experiment_id'))

    op.drop_table('explanations')
    with op.batch_alter_table('automl_studies', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_automl_studies_workspace_id'))

    op.drop_table('automl_studies')
