"""Index each pipeline's successful runs, for the SLA check

Once a minute the scheduler asks for every SLA pipeline's latest successful run. The index
on (pipeline_id, queued_at) serves that newest first until it meets a success, which for a
pipeline that keeps failing, or never succeeded, is every run it has. Measured on PostgreSQL 16
with 200,000 failed runs of one pipeline: 17,828 buffers and 88 ms before, 3 buffers and
0.04 ms with this partial index.

Revision ID: 0035
Revises: 0034
Create Date: 2026-11-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_pipeline_runs_succeeded",
        "pipeline_runs",
        ["pipeline_id", "queued_at"],
        postgresql_where=sa.text("status = 'SUCCEEDED'"),
    )


def downgrade() -> None:
    op.drop_index("ix_pipeline_runs_succeeded", table_name="pipeline_runs")
