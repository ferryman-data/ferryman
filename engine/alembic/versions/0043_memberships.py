"""Let a user belong to several organizations

A user had one organization and one role there (users.tenant_id, users.role), and a deployment one
organization (#526). memberships holds which organizations an account belongs to and its role in
each; every user's one organization and role become its first row, and the two columns go. An
organization's name becomes unique across the deployment, since someone in several chooses one by
name.

Revision ID: 0043
Revises: 0042
Create Date: 2026-11-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "memberships",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), primary_key=True),
        sa.Column("role", sa.String(length=50), nullable=False, server_default="MEMBER"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_memberships_tenant_id", "memberships", ["tenant_id"])
    op.execute("INSERT INTO memberships (user_id, tenant_id, role) SELECT id, tenant_id, role FROM users")
    op.drop_column("users", "tenant_id")
    op.drop_column("users", "role")
    # Whatever its case: the service's own check reads before it writes, and two requests can pass it.
    op.create_index("uq_tenants_name", "tenants", [sa.text("lower(name)")], unique=True)


def downgrade() -> None:
    op.drop_index("uq_tenants_name", table_name="tenants")
    op.add_column("users", sa.Column("role", sa.String(length=50), nullable=False, server_default="MEMBER"))
    op.add_column("users", sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=True))
    # A user in several organizations goes back to the one joined first.
    op.execute(
        "UPDATE users SET tenant_id = m.tenant_id, role = m.role FROM memberships m "
        "WHERE m.user_id = users.id AND m.created_at = "
        "(SELECT min(created_at) FROM memberships WHERE user_id = users.id)"
    )
    op.execute("DELETE FROM users WHERE tenant_id IS NULL")
    op.alter_column("users", "tenant_id", nullable=False)
    op.drop_index("ix_memberships_tenant_id", table_name="memberships")
    op.drop_table("memberships")
