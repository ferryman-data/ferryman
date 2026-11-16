"""A pipeline can be restarted from the beginning or from a past run

A pipeline's position (its incremental watermark or CDC position) lived only in its latest
successful run's checkpoint, and nothing could change it: re-reading after an incident meant
deleting and recreating the pipeline. `restart_from` holds where the next run reads from
instead, until a run succeeds; `restart_id` identifies that request, so the run that clears it
can't clear a newer one.

Revision ID: 0021
Revises: 0020
Create Date: 2026-10-24
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipelines", sa.Column("restart_from", sa.JSON(), nullable=True))
    op.add_column("pipelines", sa.Column("restart_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("pipelines", "restart_id")
    op.drop_column("pipelines", "restart_from")
