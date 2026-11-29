"""Keep since when a job run has waited on a person

A job run that waits at a paused pipeline, or at a paused or disabled connection, stays running,
and its job's schedule queues nothing meanwhile. waiting_since is when that wait began, and
waiting_alert_at when its one alert was raised (jobs._note_waiting). Both NULL on every run already
stored: one that is waiting now starts counting at the scheduler's next tick.

Revision ID: 0052
Revises: 0051
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("job_runs", sa.Column("waiting_since", sa.DateTime(timezone=True), nullable=True))
    op.add_column("job_runs", sa.Column("waiting_alert_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("job_runs", "waiting_alert_at")
    op.drop_column("job_runs", "waiting_since")
