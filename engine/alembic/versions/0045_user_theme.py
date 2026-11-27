"""Keep a user's theme with their account

The SPA kept the light or dark theme in the browser alone, so a choice made on one device was
not the choice on another (#524). users.theme holds it (SYSTEM, LIGHT or DARK), NULL for an
account that has chosen nothing.

Revision ID: 0045
Revises: 0044
Create Date: 2026-11-27
"""

import sqlalchemy as sa
from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("theme", sa.String(length=10), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "theme")
