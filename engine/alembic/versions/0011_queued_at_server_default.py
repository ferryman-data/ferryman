"""Give pipeline_runs.queued_at a server default

Every other timestamp has one (the convention is an application default plus a DB
default); queued_at had neither in the migrations, so an insert from outside the ORM had
to supply it or fail on NOT NULL.

Revision ID: 0011
Revises: 0010
Create Date: 2026-10-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("pipeline_runs", "queued_at", server_default=sa.func.now())


def downgrade() -> None:
    op.alter_column("pipeline_runs", "queued_at", server_default=None)
