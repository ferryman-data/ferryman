import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import sqlalchemy as sa
from sqlalchemy.orm import Session

import ferryman.db.models  # noqa: F401  (registers every model)
from ferryman import run_limits
from ferryman.db.base import Base
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.tenant import Tenant
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode
from ferryman.worker.service import BatchWorker
from ferryman.worker.signals import ShutdownFlag

# The limit's race needs real Postgres: the advisory lock is what makes two claims count one after
# the other, and SQLite takes none.


def _engine(pg_config):
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    return engine


def _connection(s, tenant, limit):
    c = Connection(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"c-{uuid.uuid4().hex[:8]}",
        connector="fake",
        config={},
        is_source=True,
        is_destination=True,
        max_concurrent_runs=limit,
    )
    s.add(c)
    s.flush()
    return c


def _queued(s, tenant, source, destination, age):
    p = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"p-{uuid.uuid4().hex[:8]}",
        source_config_id=source.id,
        destination_config_id=destination.id,
        stream="t",
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    s.add(p)
    s.flush()
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=p.id,
        status=RunStatus.QUEUED,
        queued_at=datetime.now(timezone.utc) - timedelta(seconds=age),
    )
    s.add(run)
    s.flush()
    return run.id, p.id


def _claim_at_once(engine, runs):
    # One worker per run, each claiming its own at the same moment on its own connection. Workers
    # that walk one list of candidates meet on its first row and go one at a time by that alone;
    # they pick different runs when their lists differ (one's clock is behind, a run was handed
    # back), and then only the connections' lock orders their counts.
    barrier = threading.Barrier(len(runs))
    claimed: list[uuid.UUID] = []
    errors: list[BaseException] = []

    def claim(n, run_id, pipeline_id):
        try:
            with Session(engine) as s:
                worker = BatchWorker(
                    session=s,
                    executor=MagicMock(),
                    worker_id=f"w-{n}",
                    poll_interval_seconds=0,
                    shutdown_flag=ShutdownFlag(),
                )
                barrier.wait(timeout=30)
                if worker._attempt_claim(run_id, pipeline_id):
                    claimed.append(run_id)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=claim, args=(n, *run)) for n, run in enumerate(runs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not any(t.is_alive() for t in threads), "a claim never came back"
    assert errors == []
    return claimed


def _waits_for_a_lock(engine, connection_id, waiting=1):
    # Until that many sessions are waiting on that connection's limit lock: each claim has read its
    # limits and stands at the lock. Bounded, so a claim that takes no lock fails the test.
    waiters = sa.text(
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
        "AND ((classid::bigint << 32) | objid::bigint) = :key"
    )
    found = 0
    for _ in range(500):
        with engine.connect() as c:
            found = c.scalar(waiters, {"key": run_limits.lock_key(connection_id)})
        if found >= waiting:
            return
        time.sleep(0.02)
    raise AssertionError(f"{found} of {waiting} claims ever waited on the connection's lock")


def _statuses(engine, run_ids):
    with Session(engine) as s:
        return [s.get(PipelineRun, run_id).status for run_id, _ in run_ids]


def test_workers_claiming_at_once_never_pass_the_limit(pg_config):
    # Every claim is made to stand at the lock at once, having read its limits and with its count
    # still to take: started together and left to chance, they sometimes went one after another
    # and the test passed with the lock removed (the reviews of #472). Without the lock none of
    # them ever waits, and this fails on that alone.
    engine = _engine(pg_config)
    with Session(engine) as s:
        tenant = Tenant(id=uuid.uuid4(), name=f"t-{uuid.uuid4().hex[:8]}")
        s.add(tenant)
        s.flush()
        source = _connection(s, tenant, limit=2)
        destination = _connection(s, tenant, limit=None)
        run_ids = [_queued(s, tenant, source, destination, age) for age in range(8)]
        source_id = source.id
        s.commit()

    claimed: list[bool] = []
    errors: list[BaseException] = []

    def claim(run):
        try:
            with Session(engine) as s:
                worker = BatchWorker(
                    session=s,
                    executor=MagicMock(),
                    worker_id="w",
                    poll_interval_seconds=0,
                    shutdown_flag=ShutdownFlag(),
                )
                claimed.append(worker._attempt_claim(*run))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=claim, args=(run,)) for run in run_ids]
    with Session(engine) as holder:
        run_limits.lock(holder, [source_id])
        try:
            for t in threads:
                t.start()
            _waits_for_a_lock(engine, source_id, waiting=len(run_ids))
        finally:
            # Let go whatever happened, and see every claim out, so none is left running.
            holder.rollback()
            for t in threads:
                t.join(timeout=30)
    assert not any(t.is_alive() for t in threads), "a claim never came back"

    # An answer from every claim: one that raised leaves its run queued, as a refusal does.
    assert errors == []
    assert sorted(claimed) == [False] * 6 + [True] * 2
    statuses = _statuses(engine, run_ids)
    assert statuses.count(RunStatus.CLAIMED) == 2, statuses
    assert statuses.count(RunStatus.QUEUED) == 6
    engine.dispose()


def test_runs_needing_the_same_two_limited_connections_do_not_deadlock(pg_config):
    engine = _engine(pg_config)
    for _ in range(5):
        with Session(engine) as s:
            tenant = Tenant(id=uuid.uuid4(), name=f"t-{uuid.uuid4().hex[:8]}")
            s.add(tenant)
            s.flush()
            one = _connection(s, tenant, limit=1)
            two = _connection(s, tenant, limit=1)
            run_ids = [_queued(s, tenant, one, two, 2), _queued(s, tenant, two, one, 1)]
            s.commit()

        _claim_at_once(engine, run_ids)

        statuses = _statuses(engine, run_ids)
        assert sorted(st.value for st in statuses) == ["CLAIMED", "QUEUED"], statuses
        with Session(engine) as s:
            s.execute(
                sa.update(PipelineRun)
                .where(PipelineRun.id.in_([run_id for run_id, _ in run_ids]))
                .values(status=RunStatus.CANCELED)
            )
            s.commit()
    engine.dispose()


def _claim_behind_a_held_lock(engine, source_id, run, meanwhile):
    # A claim that has read its limits and waits on the source's lock, which another claim holds;
    # `meanwhile` runs while it waits, then the lock is let go.
    result: list[bool] = []
    errors: list[BaseException] = []
    with Session(engine) as holder:
        run_limits.lock(holder, [source_id])

        def claim():
            try:
                with Session(engine) as s:
                    worker = BatchWorker(
                        session=s,
                        executor=MagicMock(),
                        worker_id="w",
                        poll_interval_seconds=0,
                        shutdown_flag=ShutdownFlag(),
                    )
                    result.append(worker._attempt_claim(*run))
            except BaseException as exc:
                errors.append(exc)

        t = threading.Thread(target=claim)
        t.start()
        try:
            _waits_for_a_lock(engine, source_id)
            meanwhile()
        finally:
            holder.rollback()
            t.join(timeout=30)
    assert not t.is_alive()
    assert errors == []
    return result[0]


def _set_limit(engine, connection_id, limit):
    with Session(engine) as s:
        s.get(Connection, connection_id).max_concurrent_runs = limit
        s.commit()


def test_a_claim_follows_a_limit_lowered_while_it_waited_for_the_lock(pg_config):
    # It read a limit of 2, waited, and counted one run held: under the limit it read, over the one
    # saved since (Copilot's review of #472).
    engine = _engine(pg_config)
    with Session(engine) as s:
        tenant = Tenant(id=uuid.uuid4(), name=f"t-{uuid.uuid4().hex[:8]}")
        s.add(tenant)
        s.flush()
        source = _connection(s, tenant, limit=2)
        destination = _connection(s, tenant, limit=None)
        held_id, _ = _queued(s, tenant, source, destination, 5)
        s.get(PipelineRun, held_id).status = RunStatus.RUNNING
        run = _queued(s, tenant, source, destination, 1)
        source_id = source.id
        s.commit()

    claimed = _claim_behind_a_held_lock(engine, source_id, run, lambda: _set_limit(engine, source_id, 1))

    assert claimed is False
    assert _statuses(engine, [run]) == [RunStatus.QUEUED]
    engine.dispose()


def test_a_claim_follows_a_limit_raised_while_it_waited_for_the_lock(pg_config):
    engine = _engine(pg_config)
    with Session(engine) as s:
        tenant = Tenant(id=uuid.uuid4(), name=f"t-{uuid.uuid4().hex[:8]}")
        s.add(tenant)
        s.flush()
        source = _connection(s, tenant, limit=1)
        destination = _connection(s, tenant, limit=None)
        held_id, _ = _queued(s, tenant, source, destination, 5)
        s.get(PipelineRun, held_id).status = RunStatus.RUNNING
        run = _queued(s, tenant, source, destination, 1)
        source_id = source.id
        s.commit()

    claimed = _claim_behind_a_held_lock(engine, source_id, run, lambda: _set_limit(engine, source_id, 2))

    assert claimed is True
    engine.dispose()


def test_a_claim_is_left_for_the_next_poll_when_another_of_its_connections_gained_a_limit(pg_config):
    # The destination had no limit when the claim read its connections, so it holds no lock for it:
    # it can't count under one now, and the next poll reads both.
    engine = _engine(pg_config)
    with Session(engine) as s:
        tenant = Tenant(id=uuid.uuid4(), name=f"t-{uuid.uuid4().hex[:8]}")
        s.add(tenant)
        s.flush()
        source = _connection(s, tenant, limit=5)
        destination = _connection(s, tenant, limit=None)
        run = _queued(s, tenant, source, destination, 1)
        source_id, destination_id = source.id, destination.id
        s.commit()

    claimed = _claim_behind_a_held_lock(engine, source_id, run, lambda: _set_limit(engine, destination_id, 5))

    assert claimed is False
    assert _statuses(engine, [run]) == [RunStatus.QUEUED]
    assert _claim_at_once(engine, [run]) == [run[0]]
    engine.dispose()


def test_a_cancel_landing_while_a_claim_waits_keeps_the_place_until_it_is_let_go(pg_config):
    # The replacement's claim has read its limits and stands at the lock when the held run is
    # canceled: the run leaves RUNNING and takes its hold in one statement, so the count the claim
    # then takes still finds the connection full (Copilot's review of #480).
    from types import SimpleNamespace

    from ferryman.api.runs import cancel_run

    engine = _engine(pg_config)
    with Session(engine) as s:
        tenant = Tenant(id=uuid.uuid4(), name=f"t-{uuid.uuid4().hex[:8]}")
        s.add(tenant)
        s.flush()
        source = _connection(s, tenant, limit=1)
        destination = _connection(s, tenant, limit=None)
        held_id, _ = _queued(s, tenant, source, destination, 5)
        token = uuid.uuid4()
        running = s.get(PipelineRun, held_id)
        running.status, running.claim_token = RunStatus.RUNNING, token
        run = _queued(s, tenant, source, destination, 1)
        source_id, tenant_id = source.id, tenant.id
        s.commit()

    def cancel():
        with Session(engine) as s:
            cancel_run(s, tenant_id, held_id, SimpleNamespace(label="ops@x.com"))

    assert _claim_behind_a_held_lock(engine, source_id, run, cancel) is False
    assert _statuses(engine, [(held_id, None), run]) == [RunStatus.CANCELED, RunStatus.QUEUED]

    # Its worker lets go: the next claim takes the place.
    with Session(engine) as s:
        run_limits.let_go(s, held_id, token)
        s.commit()
    assert _claim_at_once(engine, [run]) == [run[0]]
    engine.dispose()


def test_an_expiry_landing_while_a_claim_waits_keeps_the_place_until_it_is_let_go(pg_config):
    from ferryman.worker.heartbeat import ClaimHeartbeat

    engine = _engine(pg_config)
    with Session(engine) as s:
        tenant = Tenant(id=uuid.uuid4(), name=f"t-{uuid.uuid4().hex[:8]}")
        s.add(tenant)
        s.flush()
        source = _connection(s, tenant, limit=1)
        destination = _connection(s, tenant, limit=None)
        held_id, _ = _queued(s, tenant, source, destination, 5)
        token = uuid.uuid4()
        running = s.get(PipelineRun, held_id)
        running.status, running.claim_token = RunStatus.RUNNING, token
        run = _queued(s, tenant, source, destination, 1)
        source_id = source.id
        s.commit()

    def expire():
        assert ClaimHeartbeat(engine, held_id, token, interval_seconds=60, release_hold_seconds=600).expire()

    assert _claim_behind_a_held_lock(engine, source_id, run, expire) is False
    assert _statuses(engine, [(held_id, None), run]) == [RunStatus.FAILED, RunStatus.QUEUED]

    with Session(engine) as s:
        run_limits.let_go(s, held_id, token)
        s.commit()
    assert _claim_at_once(engine, [run]) == [run[0]]
    engine.dispose()


def test_claims_made_at_once_take_no_run_of_a_paused_connection(pg_config):
    # The claim's own UPDATE carries the connection's state (#484): candidates read before a pause
    # committed are refused by it, on Postgres as on SQLite.
    from ferryman.enums import ConnectionStatus

    engine = _engine(pg_config)
    with Session(engine) as s:
        tenant = Tenant(id=uuid.uuid4(), name=f"t-{uuid.uuid4().hex[:8]}")
        s.add(tenant)
        s.flush()
        source = _connection(s, tenant, limit=None)
        destination = _connection(s, tenant, limit=None)
        other = _connection(s, tenant, limit=None)
        held = [_queued(s, tenant, source, destination, age) for age in range(6)]
        free = [_queued(s, tenant, other, destination, age) for age in range(2)]
        source.status = ConnectionStatus.PAUSED
        source_id = source.id
        s.commit()

    claimed = _claim_at_once(engine, held + free)

    assert sorted(claimed) == sorted(run_id for run_id, _ in free)
    assert _statuses(engine, held) == [RunStatus.QUEUED] * 6

    with Session(engine) as s:
        s.get(Connection, source_id).status = ConnectionStatus.ACTIVE
        s.commit()
    assert sorted(_claim_at_once(engine, held)) == sorted(run_id for run_id, _ in held)
    engine.dispose()
