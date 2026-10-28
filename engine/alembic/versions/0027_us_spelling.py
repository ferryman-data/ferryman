"""US spelling for the stored names: CANCELED, organization

The product moved to US English. Three stored names change with it: a canceled run's status
(CANCELLED becomes CANCELED, which the code's RunStatus can no longer read otherwise), the
permission to rename the organization in custom roles (organisation:update becomes
organization:update; built-in roles and API keys never hold it as data), and the audit events
that renamed it, so the log keeps naming them.

Revision ID: 0027
Revises: 0026
Create Date: 2026-10-28
"""
from alembic import op
import sqlalchemy as sa

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None

_roles = sa.table("roles", sa.column("id", sa.Uuid()), sa.column("permissions", sa.JSON()))


def _rename(old_status, new_status, old_perm, new_perm, old_area, new_area) -> None:
    op.execute(
        sa.text("UPDATE pipeline_runs SET status = :new WHERE status = :old").bindparams(
            new=new_status, old=old_status
        )
    )
    conn = op.get_bind()
    for role_id, permissions in conn.execute(sa.select(_roles.c.id, _roles.c.permissions)).all():
        if old_perm in (permissions or []):
            renamed = [new_perm if p == old_perm else p for p in permissions]
            conn.execute(_roles.update().where(_roles.c.id == role_id).values(permissions=renamed))
    op.execute(
        sa.text("UPDATE audit_events SET action = :new WHERE action = :old").bindparams(
            new=f"{new_area}.update", old=f"{old_area}.update"
        )
    )
    op.execute(
        sa.text("UPDATE audit_events SET target_type = :new WHERE target_type = :old").bindparams(
            new=new_area, old=old_area
        )
    )


def upgrade() -> None:
    _rename("CANCELLED", "CANCELED", "organisation:update", "organization:update",
            "organisation", "organization")


def downgrade() -> None:
    _rename("CANCELED", "CANCELLED", "organization:update", "organisation:update",
            "organization", "organisation")
