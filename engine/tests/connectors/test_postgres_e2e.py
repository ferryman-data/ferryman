import uuid
from datetime import datetime, timezone

import psycopg2

from dataroute.connectors.destinations.postgres import PostgresDestination
from dataroute.connectors.registry import ConnectorRegistry
from dataroute.connectors.sources.postgres import PostgresSource
from dataroute.db.models.destination_config import DestinationConfig
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.db.models.source_config import SourceConfig
from dataroute.enums import (
    DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode,
)
from dataroute.worker.executor import RunExecutor


def test_full_load_merge_end_to_end(pg_config, session, tenant):
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.users (id int PRIMARY KEY, name text)")
        cur.execute("INSERT INTO src.users VALUES (1, 'Alice'), (2, 'Bob')")
    src.close()

    sc = SourceConfig(
        id=uuid.uuid4(), tenant_id=tenant.id, name="src", connector="postgres",
        config={**pg_config, "schema": "src"},
    )
    dc = DestinationConfig(
        id=uuid.uuid4(), tenant_id=tenant.id, name="dst", connector="postgres",
        config={**pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(), tenant_id=tenant.id, name="e2e",
        source_config_id=sc.id, destination_config_id=dc.id,
        stream="users", read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"], write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL, status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    run = PipelineRun(
        id=uuid.uuid4(), tenant_id=tenant.id, pipeline_id=pipeline.id,
        status=RunStatus.CLAIMED, queued_at=datetime.now(timezone.utc),
        worker_id="w0",
    )
    session.add(run)
    session.commit()
    session.add(RunClaim(run_id=run.id, worker_id="w0"))
    session.commit()

    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(PostgresDestination)

    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)
    executor.execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert run.records_extracted == 2
    assert run.records_written == 2

    check = psycopg2.connect(**pg_config)
    with check.cursor() as cur:
        cur.execute("SELECT name FROM dst.users ORDER BY id")
        names = [r[0] for r in cur.fetchall()]
    check.close()
    assert names == ["Alice", "Bob"]
