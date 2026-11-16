"""One active run per pipeline

A partial unique index on pipeline_runs(pipeline_id) over the active statuses. The API's
"Run now" and the scheduler each checked for an active run before inserting, without a
shared lock, so both could queue a run of the same pipeline; the two then shared one
staging table.

Existing duplicates would block the index, so surplus QUEUED runs are cancelled first:
a run that has started wins, otherwise the earliest queued. Two runs that have both
started cannot be resolved safely, and the index creation fails on them.

Revision ID: 0008
Revises: 0007
Create Date: 2026-10-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

_ACTIVE = "status IN ('CLAIMED', 'MERGING', 'QUEUED', 'RUNNING', 'STAGED')"


def upgrade() -> None:
    op.execute(
        "UPDATE pipeline_runs SET status = 'CANCELLED', completed_at = CURRENT_TIMESTAMP, "
        "error_message = 'Cancelled by migration 0008: another run of this pipeline was "
        "already active' "
        "WHERE status = 'QUEUED' AND EXISTS ("
        "SELECT 1 FROM pipeline_runs o "
        "WHERE o.pipeline_id = pipeline_runs.pipeline_id AND o.id <> pipeline_runs.id "
        f"AND o.{_ACTIVE} "
        "AND (o.status <> 'QUEUED' OR o.queued_at < pipeline_runs.queued_at "
        "OR (o.queued_at = pipeline_runs.queued_at AND o.id < pipeline_runs.id)))"
    )
    op.create_index(
        "uix_pipeline_runs_one_active",
        "pipeline_runs",
        ["pipeline_id"],
        unique=True,
        postgresql_where=sa.text(_ACTIVE),
        sqlite_where=sa.text(_ACTIVE),
    )


def downgrade() -> None:
    op.drop_index("uix_pipeline_runs_one_active", table_name="pipeline_runs")
