"""A run that was a step of a job deleted since

Deleting a job takes its job runs, and with them what said a pipeline's run had been a step. The
scheduler then took the run for the pipeline's own, and queued the retry or the next part that only
the job run may. The run now keeps that it was one. Runs of jobs deleted before this can't be told
from any other.

Revision ID: 0065
Revises: 0064
Create Date: 2026-12-25
"""

import sqlalchemy as sa
from alembic import op

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipeline_runs", sa.Column("job_deleted", sa.Boolean(), server_default=sa.false(), nullable=False))


def downgrade() -> None:
    op.drop_column("pipeline_runs", "job_deleted")
