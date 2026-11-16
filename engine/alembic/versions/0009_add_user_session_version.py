"""Add session_version to users

Session cookies are signed, not stored, so logging out or resetting a password could not
invalidate a copy of the cookie. The version is copied into the cookie at login and
compared on every request; bumping it revokes every session the user holds.

Revision ID: 0009
Revises: 0008
Create Date: 2026-10-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("session_version", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("users", "session_version")
