"""A Blob Storage connection's CSV delimiter moves to its pipelines

How a folder's files are read is a pipeline's setting now (read_config.options), not its
connection's: one storage account holds folders of different formats and delimiters. A Blob
Storage connection's csv_delimiter is copied into the read options of each pipeline on it,
which keep reading as they did, and removed from the connection, whose settings no longer
take it.

Revision ID: 0026
Revises: 0025
Create Date: 2026-10-27
"""
from alembic import op
import sqlalchemy as sa

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

_sources = sa.table(
    "source_configs",
    sa.column("id", sa.Uuid()),
    sa.column("connector", sa.String()),
    sa.column("config", sa.JSON()),
)
_pipelines = sa.table(
    "pipelines",
    sa.column("id", sa.Uuid()),
    sa.column("source_config_id", sa.Uuid()),
    sa.column("read_config", sa.JSON()),
)


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.select(_sources.c.id, _sources.c.config).where(_sources.c.connector == "azureblob")
    ).all()
    for source_id, config in rows:
        if "csv_delimiter" not in (config or {}):
            continue
        delimiter = config["csv_delimiter"]
        pipelines = conn.execute(
            sa.select(_pipelines.c.id, _pipelines.c.read_config).where(
                _pipelines.c.source_config_id == source_id
            )
        ).all()
        for pipeline_id, read_config in pipelines:
            read_config = dict(read_config or {})
            # No file_format: those pipelines keep taking the format their folder's files have.
            read_config["options"] = {**(read_config.get("options") or {}), "csv_delimiter": delimiter}
            conn.execute(
                _pipelines.update().where(_pipelines.c.id == pipeline_id).values(read_config=read_config)
            )
        conn.execute(
            _sources.update()
            .where(_sources.c.id == source_id)
            .values(config={k: v for k, v in config.items() if k != "csv_delimiter"})
        )


def downgrade() -> None:
    # The pipelines keep their options, which the earlier code ignores; their connections read
    # commas again, the earlier default.
    pass
