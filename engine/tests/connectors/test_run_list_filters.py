import uuid
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from sqlalchemy.orm import Session

import ferryman.db.models  # noqa: F401  (registers every model)
from ferryman.api import runs as runs_service
from ferryman.db.base import Base
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.tenant import Tenant
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode


def test_postgres_counts_a_runs_seconds_as_sqlite_does(pg_config):
    # The floor on the time a run worked is one expression on PostgreSQL and another on SQLite,
    # which the API's own tests run on.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    with Session(engine) as s:
        tenant = Tenant(id=uuid.uuid4(), name="t")
        connection = Connection(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="pg",
            connector="fake",
            config={},
            is_source=True,
            is_destination=True,
        )
        pipeline = Pipeline(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="p",
            source_config_id=connection.id,
            destination_config_id=connection.id,
            stream="users",
            read_strategy=ReadStrategy.FULL_LOAD,
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            target_config={"table": "users_copy"},
            schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        for row in (tenant, connection, pipeline):
            s.add(row)
            s.flush()

        def run(minutes_ago, rows, worked):
            started = now - timedelta(minutes=minutes_ago)
            added = PipelineRun(
                id=uuid.uuid4(),
                tenant_id=tenant.id,
                pipeline_id=pipeline.id,
                status=RunStatus.SUCCEEDED,
                queued_at=started,
                started_at=None if worked is None else started,
                completed_at=None if worked is None else started + timedelta(seconds=worked),
                records_extracted=rows,
            )
            s.add(added)
            s.flush()
            return str(added.id)

        run(9, 0, 60)
        run(8, 500, 4.999)
        exact = run(7, 500, 5)
        run(6, 500, None)
        newest = run(5, 1, 3600)
        s.commit()

        def ids(**floors):
            page = runs_service.list_pipeline_runs(s, tenant.id, pipeline.id, **floors)
            return [item["id"] for item in page["items"]], page["total"]

        assert ids(min_rows=1, min_seconds=5) == ([newest, exact], 2)
        assert ids(min_seconds=0)[1] == 4
        assert ids(min_rows=1)[1] == 4


def test_postgres_puts_a_run_in_the_bar_sqlite_does(pg_config, mocker):
    # A run's bar is one expression on PostgreSQL and another on SQLite, as its seconds are.
    engine = sa.create_engine(
        f"postgresql+psycopg2://{pg_config['user']}:{pg_config['password']}"
        f"@{pg_config['host']}:{pg_config['port']}/{pg_config['dbname']}"
    )
    Base.metadata.create_all(engine)
    now = datetime(2026, 12, 10, 12, 52, 30, tzinfo=timezone.utc)
    mocker.patch("ferryman.api.runs.database_now", return_value=now)
    with Session(engine) as s:
        tenant = Tenant(id=uuid.uuid4(), name="t")
        connection = Connection(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="pg",
            connector="fake",
            config={},
            is_source=True,
            is_destination=True,
        )
        pipeline = Pipeline(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="p",
            source_config_id=connection.id,
            destination_config_id=connection.id,
            stream="users",
            read_strategy=ReadStrategy.FULL_LOAD,
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            target_config={"table": "users_bars"},
            schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        for row in (tenant, connection, pipeline):
            s.add(row)
            s.flush()
        # The last second of a bar, the first instant of the next, one before the window, and
        # one a clock ahead of the database's queued.
        for at, status in (
            (datetime(2026, 12, 10, 12, 44, 59, 999999, tzinfo=timezone.utc), RunStatus.FAILED),
            (datetime(2026, 12, 10, 12, 45, tzinfo=timezone.utc), RunStatus.SUCCEEDED),
            (datetime(2026, 12, 10, 8, 59, 59, tzinfo=timezone.utc), RunStatus.SUCCEEDED),
            (datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc), RunStatus.CANCELED),
            (datetime(2026, 12, 10, 13, 5, tzinfo=timezone.utc), RunStatus.QUEUED),
        ):
            s.add(
                PipelineRun(id=uuid.uuid4(), tenant_id=tenant.id, pipeline_id=pipeline.id, status=status, queued_at=at)
            )
            s.flush()
        s.commit()
        counts = runs_service.run_counts(s, tenant.id, "4h")
        bars = [{k: v for k, v in b.items() if k != "at" and v} for b in counts["buckets"]]
        assert bars == [{"canceled": 1}, *[{}] * 13, {"failed": 1}, {"succeeded": 1, "active": 1}]
        assert counts["since"] == "2026-12-10T09:00:00+00:00"
        assert counts["latest_run_at"] == "2026-12-10T13:05:00+00:00"
