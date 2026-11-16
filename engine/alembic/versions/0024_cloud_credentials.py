"""An organisation's cloud credentials

Connections signed in with a database user and password only. A cloud credential (an Entra
service principal, an AWS access key) is set up once for the organisation and used by
connections that sign in with a cloud identity. Its secret is kept in `secrets`, like a
connection's password; `access_roles` names the roles, besides Admin, that may use it.

Revision ID: 0024
Revises: 0023
Create Date: 2026-10-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cloud_credentials",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("provider", sa.String(10), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("secret_id", sa.Uuid(), sa.ForeignKey("secrets.id"), nullable=False),
        sa.Column("access_roles", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "name", name="uq_cloud_credentials_tenant_name"),
    )


def downgrade() -> None:
    op.drop_table("cloud_credentials")
