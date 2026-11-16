"""A connection can be restricted to some roles, and an API key to some connections

`connections:use` reached every connection of a tenant: whoever held it could send any stored
credentials anywhere a test, a table list or a new pipeline would take them. `access_roles` on a
connection names the roles (besides the built-in Admin) that may use it; NULL keeps today's
"everyone with connections:use". A key has no role, so `api_keys.connection_ids` lists the
restricted connections it may use.

Revision ID: 0022
Revises: 0021
Create Date: 2026-10-25
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("source_configs", sa.Column("access_roles", sa.JSON(), nullable=True))
    op.add_column("destination_configs", sa.Column("access_roles", sa.JSON(), nullable=True))
    op.add_column("api_keys", sa.Column("connection_ids", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("api_keys", "connection_ids")
    op.drop_column("destination_configs", "access_roles")
    op.drop_column("source_configs", "access_roles")
