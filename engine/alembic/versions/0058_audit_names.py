"""Audit names

An audit event about a run, a job run or a schema created through a connection kept only ids, so the
log showed "run 1a2b3c4d". New events keep the pipeline's, the job's or the connection's name; this
gives the events already there the name each has now, where it still exists. Data only.

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-04
"""

from alembic import op

revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE audit_events e SET target_name = p.name FROM pipelines p "
        "WHERE e.target_type = 'run' AND e.target_name IS NULL "
        "AND p.tenant_id = e.tenant_id AND CAST(p.id AS text) = e.detail->>'pipeline_id'"
    )
    op.execute(
        "UPDATE audit_events e SET target_name = j.name FROM jobs j "
        "WHERE e.target_type = 'job_run' AND e.target_name IS NULL "
        "AND j.tenant_id = e.tenant_id AND CAST(j.id AS text) = e.detail->>'job_id'"
    )
    op.execute(
        "UPDATE audit_events e SET target_name = c.name FROM connections c "
        "WHERE e.action = 'connection.create_namespace' AND e.target_name IS NULL "
        "AND c.tenant_id = e.tenant_id AND CAST(c.id AS text) = e.target_id"
    )
    op.execute(
        "UPDATE audit_events e "
        "SET detail = CAST(CAST(e.detail AS jsonb) || jsonb_build_object('connection_name', c.name) AS json) "
        "FROM connections c "
        "WHERE e.action = 'pipeline.restart' AND e.detail->>'connection_name' IS NULL "
        "AND c.tenant_id = e.tenant_id AND CAST(c.id AS text) = e.detail->>'connection_id'"
    )


def downgrade() -> None:
    pass
