"""Keep how each step came out when a job run fails

A job run that failed kept only where it stopped, the first step of its group. Of steps that ran
side by side it did not say which one ended it, so a step with no attempt of its own (its pipeline
paused, so it never started) was shown as failed beside the one that did fail. ended_steps keeps
each step of that group's outcome (jobs.advance). Runs already stored have none, and show as
before.

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("job_runs", sa.Column("ended_steps", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("job_runs", "ended_steps")
