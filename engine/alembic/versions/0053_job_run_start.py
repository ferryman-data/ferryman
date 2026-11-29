"""Let a job run begin at a step

A job run always began at its first step, so a failure at the last step meant every step again.
start_position is the first step of the group a run began at, skipped the steps of that group it
leaves out, and retry_of the run it retries (jobs.queue_run). Every run already stored began at
its first step.

Revision ID: 0053
Revises: 0052
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("job_runs", sa.Column("start_position", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("job_runs", sa.Column("skipped", sa.JSON(), nullable=True))
    op.add_column("job_runs", sa.Column("retry_of", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("job_runs", "retry_of")
    op.drop_column("job_runs", "skipped")
    op.drop_column("job_runs", "start_position")
