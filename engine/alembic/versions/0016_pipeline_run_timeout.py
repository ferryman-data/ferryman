"""Add a per-pipeline run time limit

A run stuck inside a connector call kept its claim, and so its pipeline, forever. NULL on every
existing pipeline: it takes the deployment's DATAROUTE_RUN_TIMEOUT_SECONDS until set.

Revision ID: 0016
Revises: 0015
Create Date: 2026-10-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipelines", sa.Column("run_timeout_seconds", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("pipelines", "run_timeout_seconds")
