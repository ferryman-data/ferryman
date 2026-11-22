import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa

from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.enums import (
    HELD_RUN_STATUSES,
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)
from ferryman.run_limits import has_room, held, limited, may_start


def _connection(session, tenant, limit=None, both=False):
    c = Connection(
        is_source=True,
        is_destination=both,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"c-{uuid.uuid4().hex[:8]}",
        connector="fake",
        config={},
        max_concurrent_runs=limit,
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
    return p


def _run(session, tenant, source, destination, status=RunStatus.QUEUED, age=0):
    p = _pipeline(session, tenant, source, destination)
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=p.id,
        status=status,
        queued_at=datetime.now(timezone.utc) - timedelta(seconds=age),
    )
    session.add(run)
    session.commit()
    return run


def _startable(session):
    return set(session.scalars(sa.select(PipelineRun.id).where(PipelineRun.status == RunStatus.QUEUED, may_start())))


def test_a_run_on_a_full_source_may_not_start(session, tenant, dest_config):
    source = _connection(session, tenant, limit=1)
    _run(session, tenant, source, dest_config, RunStatus.RUNNING)
    _run(session, tenant, source, dest_config)

    assert _startable(session) == set()


def test_a_run_on_a_full_destination_may_not_start(session, tenant, source_config):
    destination = _connection(session, tenant, limit=1, both=True)
    _run(session, tenant, source_config, destination, RunStatus.MERGING)
    _run(session, tenant, source_config, destination)

    assert _startable(session) == set()


def test_a_run_under_the_limit_may_start(session, tenant, dest_config):
    source = _connection(session, tenant, limit=2)
    _run(session, tenant, source, dest_config, RunStatus.RUNNING)
    waiting = _run(session, tenant, source, dest_config)

    assert _startable(session) == {waiting.id}


def test_a_run_on_another_connection_may_start(session, tenant, source_config, dest_config):
    full = _connection(session, tenant, limit=1)
    _run(session, tenant, full, dest_config, RunStatus.RUNNING)
    _run(session, tenant, full, dest_config)
    elsewhere = _run(session, tenant, source_config, dest_config)

    assert _startable(session) == {elsewhere.id}


def test_no_limit_means_every_queued_run_may_start(session, tenant, source_config, dest_config):
    for _ in range(3):
        _run(session, tenant, source_config, dest_config, RunStatus.RUNNING)
    waiting = _run(session, tenant, source_config, dest_config)

    assert _startable(session) == {waiting.id}


def test_queued_runs_do_not_count_as_held(session, tenant, dest_config):
    source = _connection(session, tenant, limit=1)
    first = _run(session, tenant, source, dest_config)
    second = _run(session, tenant, source, dest_config)

    assert _startable(session) == {first.id, second.id}


@pytest.mark.parametrize("status", sorted(HELD_RUN_STATUSES, key=lambda s: s.value))
def test_each_held_status_counts(status, session, tenant, dest_config):
    source = _connection(session, tenant, limit=1)
    _run(session, tenant, source, dest_config, status)
    _run(session, tenant, source, dest_config)

    assert _startable(session) == set()
    assert held(session, [source.id]) == {source.id: 1}


@pytest.mark.parametrize(
    "status",
    [RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELED, RunStatus.CONFIG_ERROR, RunStatus.QUEUED],
)
def test_a_finished_or_requeued_run_frees_its_place(status, session, tenant, dest_config):
    source = _connection(session, tenant, limit=1)
    was_held = _run(session, tenant, source, dest_config, RunStatus.RUNNING)
    waiting = _run(session, tenant, source, dest_config)
    assert _startable(session) == set()

    session.execute(sa.update(PipelineRun).where(PipelineRun.id == was_held.id).values(status=status))
    session.commit()

    assert waiting.id in _startable(session)
    assert held(session, [source.id]) == {source.id: 0}


def test_one_connection_for_both_ends_counts_once(session, tenant):
    both = _connection(session, tenant, limit=2, both=True)
    _run(session, tenant, both, both, RunStatus.RUNNING)
    waiting = _run(session, tenant, both, both)

    assert held(session, [both.id]) == {both.id: 1}
    assert _startable(session) == {waiting.id}


def test_held_gives_zero_for_a_connection_with_no_runs(session, tenant, source_config):
    assert held(session, [source_config.id]) == {source_config.id: 0}
    assert held(session, []) == {}


def test_limited_lists_the_source_before_the_destination(session, tenant):
    for _ in range(8):
        source = _connection(session, tenant, limit=3)
        destination = _connection(session, tenant, limit=4, both=True)
        p = _pipeline(session, tenant, source, destination)

        assert [c.id for c in limited(session, [p.id])[p.id]] == [source.id, destination.id]


def test_limited_names_one_connection_used_for_both_ends_once(session, tenant):
    both = _connection(session, tenant, limit=2, both=True)
    p = _pipeline(session, tenant, both, both)

    assert [c.id for c in limited(session, [p.id])[p.id]] == [both.id]


def test_limited_leaves_out_a_pipeline_with_no_limit(session, tenant, source_config, dest_config):
    unlimited = _pipeline(session, tenant, source_config, dest_config)
    source = _connection(session, tenant, limit=1)
    one = _pipeline(session, tenant, source, dest_config)

    found = limited(session, [unlimited.id, one.id])

    assert list(found) == [one.id]
    assert [c.id for c in found[one.id]] == [source.id]
    assert limited(session, []) == {}


def test_a_pipeline_with_no_limited_connection_has_room(session, tenant, source_config, dest_config):
    for _ in range(3):
        _run(session, tenant, source_config, dest_config, RunStatus.RUNNING)
    p = _pipeline(session, tenant, source_config, dest_config)

    assert has_room(session, p.id) is True


def test_room_is_what_every_limited_connection_has_left(session, tenant):
    source = _connection(session, tenant, limit=1)
    destination = _connection(session, tenant, limit=1, both=True)
    other = _connection(session, tenant)
    p = _pipeline(session, tenant, source, destination)
    assert has_room(session, p.id) is True

    on_destination = _run(session, tenant, other, destination, RunStatus.RUNNING)
    assert has_room(session, p.id) is False

    session.execute(sa.update(PipelineRun).where(PipelineRun.id == on_destination.id).values(status=RunStatus.FAILED))
    session.commit()
    assert has_room(session, p.id) is True


def _released(session, tenant, source, destination, status, until):
    run = _run(session, tenant, source, destination, status)
    session.execute(sa.update(PipelineRun).where(PipelineRun.id == run.id).values(releasing_until=until))
    session.commit()
    return run


@pytest.mark.parametrize("status", [RunStatus.CANCELED, RunStatus.FAILED])
def test_a_run_ended_from_outside_keeps_its_place_until_its_worker_lets_go(status, session, tenant, dest_config):
    # Canceled, or expired at its time limit: its worker is only asked to stop, and still holds
    # the connection (#478).
    source = _connection(session, tenant, limit=1)
    _released(session, tenant, source, dest_config, status, datetime.now(timezone.utc) + timedelta(minutes=5))
    waiting = _run(session, tenant, source, dest_config)

    assert _startable(session) == set()
    assert held(session, [source.id]) == {source.id: 1}
    assert has_room(session, waiting.pipeline_id) is False


def test_the_place_is_free_once_the_worker_has_let_go(session, tenant, dest_config):
    source = _connection(session, tenant, limit=1)
    ended = _released(
        session, tenant, source, dest_config, RunStatus.CANCELED, datetime.now(timezone.utc) + timedelta(minutes=5)
    )
    waiting = _run(session, tenant, source, dest_config)

    session.execute(sa.update(PipelineRun).where(PipelineRun.id == ended.id).values(releasing_until=None))
    session.commit()

    assert _startable(session) == {waiting.id}
    assert held(session, [source.id]) == {source.id: 0}


def test_a_hold_nobody_let_go_of_runs_out(session, tenant, dest_config):
    # Its worker died, or its call never returns: the place is not held for good.
    source = _connection(session, tenant, limit=1)
    _released(
        session, tenant, source, dest_config, RunStatus.CANCELED, datetime.now(timezone.utc) - timedelta(seconds=1)
    )
    waiting = _run(session, tenant, source, dest_config)

    assert _startable(session) == {waiting.id}
    assert held(session, [source.id]) == {source.id: 0}
    assert has_room(session, waiting.pipeline_id) is True


def test_a_releasing_run_on_one_connection_for_both_ends_counts_once(session, tenant):
    both = _connection(session, tenant, limit=2, both=True)
    _released(session, tenant, both, both, RunStatus.CANCELED, datetime.now(timezone.utc) + timedelta(minutes=5))

    assert held(session, [both.id]) == {both.id: 1}


def test_a_held_run_and_a_releasing_one_count_together(session, tenant, dest_config):
    source = _connection(session, tenant, limit=2)
    _run(session, tenant, source, dest_config, RunStatus.RUNNING)
    _released(session, tenant, source, dest_config, RunStatus.FAILED, datetime.now(timezone.utc) + timedelta(minutes=5))
    _run(session, tenant, source, dest_config)

    assert held(session, [source.id]) == {source.id: 2}
    assert _startable(session) == set()
