"""Add claim_token to pipeline_runs

Fences executor writes to the worker that currently holds the claim: the stale-claim
sweep re-queues a run and another worker claims it with a new token, so the original
worker's status, checkpoint and claim-delete writes stop matching instead of clobbering
the new owner's.

Revision ID: 0007
Revises: 0006
Create Date: 2026-10-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipeline_runs", sa.Column("claim_token", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("pipeline_runs", "claim_token")
