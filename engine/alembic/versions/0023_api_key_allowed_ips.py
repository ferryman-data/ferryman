"""An API key can be limited to some client addresses

A leaked key worked from anywhere. `api_keys.allowed_ips` lists the addresses and ranges a key
may be used from; NULL or an empty list keeps today's "any address".

Revision ID: 0023
Revises: 0022
Create Date: 2026-10-25
"""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("api_keys", sa.Column("allowed_ips", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("api_keys", "allowed_ips")
