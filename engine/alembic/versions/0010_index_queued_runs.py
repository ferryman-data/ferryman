"""Index queued runs for the worker's claim poll

Every worker polls "status = 'QUEUED' ORDER BY queued_at LIMIT 10" every few seconds,
and no index supported it, so each poll scanned pipeline_runs, the table that grows with
every run. A partial index over the QUEUED rows stays as small as the queue.

Revision ID: 0010
Revises: 0009
Create Date: 2026-10-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_pipeline_runs_queued",
        "pipeline_runs",
        ["queued_at"],
        postgresql_where=sa.text("status = 'QUEUED'"),
        sqlite_where=sa.text("status = 'QUEUED'"),
    )


def downgrade() -> None:
    op.drop_index("ix_pipeline_runs_queued", table_name="pipeline_runs")
