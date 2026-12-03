"""Job parameters

A SQL step's text can name values (#582): the job run's own, parameters the job defines and a run
may be given, and what an earlier step produced. jobs.parameters holds the job's definitions,
job_runs.parameters the values a run was queued with, job_runs.outputs what each finished step
produced, sql_step_runs.parameters the values an attempt sent, and pipeline_runs.read_from the
watermark an INCREMENTAL run read from, which a later step names as watermark_before. Rows already
stored have none of them.

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-02
"""

import sqlalchemy as sa
from alembic import op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("parameters", sa.JSON(), nullable=True))
    op.add_column("job_runs", sa.Column("parameters", sa.JSON(), nullable=True))
    op.add_column("job_runs", sa.Column("outputs", sa.JSON(), nullable=True))
    op.add_column("sql_step_runs", sa.Column("parameters", sa.JSON(), nullable=True))
    op.add_column("pipeline_runs", sa.Column("read_from", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("pipeline_runs", "read_from")
    op.drop_column("sql_step_runs", "parameters")
    op.drop_column("job_runs", "outputs")
    op.drop_column("job_runs", "parameters")
    op.drop_column("jobs", "parameters")
