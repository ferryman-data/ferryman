import uuid
from collections.abc import Collection

import sqlalchemy as sa
from sqlalchemy.orm import Session, aliased

from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.enums import ConnectionStatus

# A connection that is not ACTIVE holds every pipeline that reads or writes through it (#484): no
# run is queued or started for one, whatever the pipeline's own status says, and that status is
# never changed by it. A run in progress is left to finish; a queued one stays queued.


def _uses(pipeline, connection) -> sa.ColumnElement[bool]:
    return sa.or_(pipeline.source_config_id == connection.id, pipeline.destination_config_id == connection.id)


def pipeline_is_held(pipeline=Pipeline) -> sa.ColumnElement[bool]:
    # For a select from Pipeline (or an alias of it).
    connection = aliased(Connection)
    return (
        sa.select(sa.literal(1))
        .select_from(connection)
        .where(_uses(pipeline, connection), connection.status != ConnectionStatus.ACTIVE)
        .correlate(pipeline)
        .exists()
    )


def run_is_held() -> sa.ColumnElement[bool]:
    # For a select from, or an UPDATE of, PipelineRun.
    connection = aliased(Connection)
    own = aliased(Pipeline)
    return (
        sa.select(sa.literal(1))
        .select_from(own)
        .join(connection, _uses(own, connection))
        .where(own.id == PipelineRun.pipeline_id, connection.status != ConnectionStatus.ACTIVE)
        .correlate(PipelineRun)
        .exists()
    )


def holders(session: Session, pipeline_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, Connection]:
    # The connection holding each held pipeline: a disabled one before a paused one, the source's
    # before the destination's. A pipeline that isn't held is absent.
    if not pipeline_ids:
        return {}
    rows = session.execute(
        sa.select(Pipeline.id, Pipeline.source_config_id, Connection)
        .join(Connection, _uses(Pipeline, Connection))
        .where(Pipeline.id.in_(pipeline_ids), Connection.status != ConnectionStatus.ACTIVE)
        .execution_options(populate_existing=True)
    ).all()
    found: dict[uuid.UUID, Connection] = {}
    by_weight = sorted(rows, key=lambda row: (row[2].status != ConnectionStatus.DISABLED, row[2].id != row[1]))
    for pipeline_id, _source_id, connection in by_weight:
        found.setdefault(pipeline_id, connection)
    return found


_BACK = {ConnectionStatus.PAUSED: "resumed", ConnectionStatus.DISABLED: "enabled"}


def held_reason(connection: Connection) -> str:
    # Why nothing runs through it, for whoever asked for a run.
    state = connection.status.value.lower()
    return f"{connection.name} is {state}: nothing runs through it until it is {_BACK[connection.status]}."


def disabled_reason(connection: Connection) -> str:
    return f"{connection.name} is disabled: no pipeline can be created on it until it is enabled."
