"""Which process made a claim

A run named its worker only by worker_id, which two workers share when they are started with one
FERRYMAN_WORKER_ID, so the Processes page showed each of them the other's runs. A claim now also
keeps the id of the claiming worker's row in processes.

Revision ID: 0059
Revises: 0058
Create Date: 2026-12-04
"""

import sqlalchemy as sa
from alembic import op

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipeline_runs", sa.Column("process_id", sa.Uuid(), nullable=True))
    op.add_column("sql_step_runs", sa.Column("process_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("sql_step_runs", "process_id")
    op.drop_column("pipeline_runs", "process_id")
