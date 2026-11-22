import threading
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import sqlalchemy as sa
from sqlalchemy.orm import Session

import ferryman.db.models  # noqa: F401  (registers every model)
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


def _statuses(engine, run_ids):
    with Session(engine) as s:
        return [s.get(PipelineRun, run_id).status for run_id, _ in run_ids]


def test_workers_claiming_at_once_never_pass_the_limit(pg_config):
    engine = _engine(pg_config)
    with Session(engine) as s:
        tenant = Tenant(id=uuid.uuid4(), name=f"t-{uuid.uuid4().hex[:8]}")
        s.add(tenant)
        s.flush()
        source = _connection(s, tenant, limit=2)
        destination = _connection(s, tenant, limit=None)
        run_ids = [_queued(s, tenant, source, destination, age) for age in range(12)]
        s.commit()

    claimed = _claim_at_once(engine, run_ids)

    statuses = _statuses(engine, run_ids)
    assert statuses.count(RunStatus.CLAIMED) == 2, statuses
    assert statuses.count(RunStatus.QUEUED) == 10
    assert len(claimed) == 2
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
