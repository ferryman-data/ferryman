"""Give every connection in an organization its own name

The wizard's pickers and the pipeline page tell connections apart by name alone, and two could
share one. The API now refuses a second connection of a name; this renames the ones already
stored, then adds the constraint. In each organization the oldest keeps its name and every later
one takes the next free "name (n)".

Revision ID: 0032
Revises: 0031
Create Date: 2026-10-30
"""
from alembic import op
import sqlalchemy as sa

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

_LENGTH = 255  # connections.name


def _free_name(name: str, taken: set[str]) -> str:
    n = 2
    while True:
        suffix = f" ({n})"
        candidate = name[: _LENGTH - len(suffix)] + suffix
        if candidate not in taken:
            return candidate
        n += 1


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, tenant_id, name FROM connections WHERE (tenant_id, name) IN "
            "(SELECT tenant_id, name FROM connections GROUP BY tenant_id, name HAVING count(*) > 1) "
            "ORDER BY created_at, id"
        )
    ).all()
    taken: dict = {}  # tenant -> every name in use there, renames included
    kept: set = set()  # (tenant, name) already claimed by an older connection
    for row_id, tenant_id, name in rows:
        if tenant_id not in taken:
            taken[tenant_id] = set(
                conn.execute(
                    sa.text("SELECT name FROM connections WHERE tenant_id = :t"), {"t": tenant_id}
                ).scalars()
            )
        if (tenant_id, name) not in kept:
            kept.add((tenant_id, name))
            continue
        new_name = _free_name(name, taken[tenant_id])
        taken[tenant_id].add(new_name)
        conn.execute(
            sa.text("UPDATE connections SET name = :n WHERE id = :id"), {"n": new_name, "id": row_id}
        )
    op.create_unique_constraint("uix_connection_tenant_name", "connections", ["tenant_id", "name"])


def downgrade() -> None:
    # The renamed connections keep their new names: which ones shared a name isn't kept.
    op.drop_constraint("uix_connection_tenant_name", "connections", type_="unique")
