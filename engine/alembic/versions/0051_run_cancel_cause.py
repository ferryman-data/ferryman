"""Keep what canceled a queued run

A pause, an edit, a restart, a connection's move, Run now and a delete each cancel a pipeline's
queued runs, and said which only in the run's message. A job run whose step that run was has to
tell an attempt it still owes from one that was replaced (jobs._pipeline_step), which words can't
carry. NULL on every run already stored, and on one a person cancels.

Revision ID: 0051
Revises: 0050
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipeline_runs", sa.Column("cancel_cause", sa.String(length=50), nullable=True))


def downgrade() -> None:
    op.drop_column("pipeline_runs", "cancel_cause")
