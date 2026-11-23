import uuid
from datetime import datetime, timezone

import pytest
import sqlalchemy as sa

from ferryman.connection_state import holders, pipeline_is_held, run_is_held
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.enums import (
    ConnectionStatus,
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)

_HELD = [ConnectionStatus.PAUSED, ConnectionStatus.DISABLED]


def _connection(session, tenant, status=ConnectionStatus.ACTIVE, both=False):
    c = Connection(
        is_source=True,
        is_destination=both,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"c-{uuid.uuid4().hex[:8]}",
        connector="fake",
        config={},
        status=status,
    )
    session.add(c)
    session.flush()
    return c


def _pipeline(session, tenant, source, destination):
    p = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"p-{uuid.uuid4().hex[:8]}",
        source_config_id=source.id,
        destination_config_id=destination.id,
        stream="tbl",
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(p)
    session.flush()
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=p.id,
        status=RunStatus.QUEUED,
        queued_at=datetime.now(timezone.utc),
    )
    session.add(run)
    session.commit()
    return p, run


def _held_pipelines(session):
    return set(session.scalars(sa.select(Pipeline.id).where(pipeline_is_held())))


def _held_runs(session):
    return set(session.scalars(sa.select(PipelineRun.id).where(run_is_held())))


def test_a_connection_is_active_unless_told_otherwise(session, tenant):
    c = Connection(is_source=True, id=uuid.uuid4(), tenant_id=tenant.id, name="new", connector="fake", config={})
    session.add(c)
    session.commit()
    session.refresh(c)

    assert c.status == ConnectionStatus.ACTIVE


def test_pipelines_on_active_connections_are_not_held(session, tenant):
    p, run = _pipeline(session, tenant, _connection(session, tenant), _connection(session, tenant, both=True))

    assert _held_pipelines(session) == set()
    assert _held_runs(session) == set()
    assert holders(session, [p.id]) == {}


@pytest.mark.parametrize("status", _HELD)
def test_a_pipeline_is_held_by_its_source(status, session, tenant):
    source = _connection(session, tenant, status)
    p, run = _pipeline(session, tenant, source, _connection(session, tenant, both=True))
    other, other_run = _pipeline(session, tenant, _connection(session, tenant), _connection(session, tenant, both=True))

    assert _held_pipelines(session) == {p.id}
    assert _held_runs(session) == {run.id}
    assert holders(session, [p.id, other.id])[p.id].id == source.id
    assert other.id not in holders(session, [p.id, other.id])


@pytest.mark.parametrize("status", _HELD)
def test_a_pipeline_is_held_by_its_destination(status, session, tenant):
    destination = _connection(session, tenant, status, both=True)
    p, run = _pipeline(session, tenant, _connection(session, tenant), destination)

    assert _held_pipelines(session) == {p.id}
    assert _held_runs(session) == {run.id}
    assert holders(session, [p.id])[p.id].id == destination.id


def test_a_disabled_connection_is_named_before_a_paused_one(session, tenant):
    paused_source = _connection(session, tenant, ConnectionStatus.PAUSED)
    disabled_destination = _connection(session, tenant, ConnectionStatus.DISABLED, both=True)
    p, _ = _pipeline(session, tenant, paused_source, disabled_destination)

    assert holders(session, [p.id])[p.id].id == disabled_destination.id


def test_the_source_is_named_when_both_are_held_alike(session, tenant):
    for _ in range(6):
        source = _connection(session, tenant, ConnectionStatus.PAUSED)
        destination = _connection(session, tenant, ConnectionStatus.PAUSED, both=True)
        p, _ = _pipeline(session, tenant, source, destination)

        assert holders(session, [p.id])[p.id].id == source.id


def test_one_connection_for_both_ends_holds_once(session, tenant):
    both = _connection(session, tenant, ConnectionStatus.PAUSED, both=True)
    p, run = _pipeline(session, tenant, both, both)

    assert _held_pipelines(session) == {p.id}
    assert holders(session, [p.id])[p.id].id == both.id
    assert holders(session, []) == {}
