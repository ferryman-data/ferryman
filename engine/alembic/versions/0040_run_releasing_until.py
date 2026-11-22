"""Keep a canceled run's place under a limit until its worker lets go

A run canceled, or expired at its time limit, left its connections' count of runs at once the moment
its status was written, while its worker was only asked to stop and still held the database: the run
taken in its place overlapped it (#478). pipeline_runs.releasing_until is until when such a run still
counts, and releasing_token the claim that was ended; that claim's worker clears them once its connectors are closed, and it runs out by itself for a worker
that never does. NULL on every other run, as on every run so far. The index is what the count reads.

Revision ID: 0040
Revises: 0039
Create Date: 2026-11-22
"""

import sqlalchemy as sa
from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipeline_runs", sa.Column("releasing_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column("pipeline_runs", sa.Column("releasing_token", sa.Uuid, nullable=True))
    op.create_index(
        "ix_pipeline_runs_releasing",
        "pipeline_runs",
        ["pipeline_id"],
        postgresql_where=sa.text("releasing_until IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_pipeline_runs_releasing", table_name="pipeline_runs")
    op.drop_column("pipeline_runs", "releasing_token")
    op.drop_column("pipeline_runs", "releasing_until")
