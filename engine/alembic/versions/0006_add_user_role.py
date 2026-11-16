"""Add role to users

Existing users are backfilled to ADMIN: there is one account today and it is the
administrator, so defaulting it to MEMBER would lock everyone out of the admin area
this migration exists to enable.

Revision ID: 0006
Revises: 0005
Create Date: 2026-08-05
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("role", sa.String(50), nullable=False, server_default="MEMBER"),
    )
    op.execute("UPDATE users SET role = 'ADMIN'")


def downgrade() -> None:
    op.drop_column("users", "role")
