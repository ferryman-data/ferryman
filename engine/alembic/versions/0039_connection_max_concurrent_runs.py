"""Let a connection limit how many runs use it at once

Nothing limited how many runs read or wrote through one connection at a time: every worker could be
loading from one server (#465). connections.max_concurrent_runs is the most runs a connection
carries at once, NULL for no limit, as every connection has until it is given one. The index is what
the worker's claim counts against: the runs workers hold (claimed, running, staged, merging), a
handful at any time.

Revision ID: 0039
Revises: 0038
Create Date: 2026-11-22
"""

import sqlalchemy as sa
from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None

_HELD = "status IN ('CLAIMED', 'MERGING', 'RUNNING', 'STAGED')"


def upgrade() -> None:
    op.add_column("connections", sa.Column("max_concurrent_runs", sa.Integer, nullable=True))
    op.create_index("ix_pipeline_runs_held", "pipeline_runs", ["pipeline_id"], postgresql_where=sa.text(_HELD))


def downgrade() -> None:
    op.drop_index("ix_pipeline_runs_held", table_name="pipeline_runs")
    op.drop_column("connections", "max_concurrent_runs")
