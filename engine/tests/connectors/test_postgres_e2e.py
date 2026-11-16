import uuid
from datetime import datetime, timezone

import psycopg2
import pytest
import sqlalchemy as sa

from ferryman.connectors.destinations.postgres import PostgresDestination
from ferryman.connectors.registry import ConnectorRegistry
from ferryman.connectors.sources.postgres import PostgresSource
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)
from ferryman.worker.executor import RunExecutor


def test_full_load_merge_end_to_end(pg_config, session, tenant):
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.users (id int PRIMARY KEY, name text)")
        cur.execute("INSERT INTO src.users VALUES (1, 'Alice'), (2, 'Bob')")
    src.close()

    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="postgres",
        config={**pg_config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="e2e",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="users",
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.CLAIMED,
        claim_token=uuid.uuid4(),
        queued_at=datetime.now(timezone.utc),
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


def test_a_successful_run_leaves_no_staging_table_end_to_end(pg_config, session, tenant):
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.users (id int PRIMARY KEY, name text)")
        cur.execute("INSERT INTO src.users VALUES (1, 'Alice')")
    src.close()
    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="postgres",
        config={**pg_config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="alone",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="users",
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.CLAIMED,
        claim_token=uuid.uuid4(),
        queued_at=datetime.now(timezone.utc),
        worker_id="w0",
    )
    session.add(run)
    session.commit()
    session.add(RunClaim(run_id=run.id, worker_id="w0"))
    session.commit()
    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(PostgresDestination)

    RunExecutor(session=session, registry=registry, worker_id="w0").execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    check = psycopg2.connect(**pg_config)
    with check.cursor() as cur:
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'dst'")
        tables = sorted(name for (name,) in cur.fetchall())
    check.close()
    assert tables == ["users"]


def test_incremental_two_run_merge_end_to_end(pg_config, session, tenant):
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, name text, updated_at timestamptz)")
        cur.execute(
            "INSERT INTO src.items VALUES (1, 'a', '2026-01-01T00:00:00+00'), (2, 'b', '2026-01-02T00:00:00+00')"
        )

    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="postgres",
        config={**pg_config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="inc-e2e",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="items",
        read_strategy=ReadStrategy.INCREMENTAL,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        read_config={"cursor_column": "updated_at"},
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()

    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(PostgresDestination)
    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)

    def _run():
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.CLAIMED,
            claim_token=uuid.uuid4(),
            queued_at=datetime.now(timezone.utc),
            worker_id="w0",
        )
        session.add(run)
        session.commit()
        session.add(RunClaim(run_id=run.id, worker_id="w0"))
        session.commit()
        executor.execute(run.id)
        session.refresh(run)
        return run

    run1 = _run()
    assert run1.status == RunStatus.SUCCEEDED, run1.error_message
    assert run1.records_extracted == 2
    assert run1.checkpoint_data["cursor_value"] == "2026-01-02T00:00:00+00:00"

    # New row arrives after the first run's watermark.
    with src.cursor() as cur:
        cur.execute("INSERT INTO src.items VALUES (3, 'c', '2026-01-03T00:00:00+00')")
    src.close()

    run2 = _run()
    assert run2.status == RunStatus.SUCCEEDED, run2.error_message
    # Inclusive boundary re-reads row 2 and the new row 3.
    assert run2.records_extracted == 2
    assert run2.checkpoint_data["cursor_value"] == "2026-01-03T00:00:00+00:00"

    check = psycopg2.connect(**pg_config)
    with check.cursor() as cur:
        cur.execute("SELECT id, name FROM dst.items ORDER BY id")
        rows = cur.fetchall()
    check.close()
    assert rows == [(1, "a"), (2, "b"), (3, "c")]


def test_cdc_end_to_end(cdc_pg_config, session, tenant):
    src = psycopg2.connect(**cdc_pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, name text)")

    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="postgres",
        config={**cdc_pg_config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**cdc_pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="cdc-e2e",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="items",
        read_strategy=ReadStrategy.CDC,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.HARD_DELETE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()

    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(PostgresDestination)
    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)

    def _run():
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.CLAIMED,
            claim_token=uuid.uuid4(),
            queued_at=datetime.now(timezone.utc),
            worker_id="w0",
        )
        session.add(run)
        session.commit()
        session.add(RunClaim(run_id=run.id, worker_id="w0"))
        session.commit()
        executor.execute(run.id)
        session.refresh(run)
        return run

    def _dst_rows():
        check = psycopg2.connect(**cdc_pg_config)
        with check.cursor() as cur:
            cur.execute("SELECT id, name FROM dst.items ORDER BY id")
            rows = cur.fetchall()
        check.close()
        return rows

    run1 = _run()  # creates slot, captures nothing pre-existing
    assert run1.status == RunStatus.SUCCEEDED, run1.error_message

    with src.cursor() as cur:
        cur.execute("INSERT INTO src.items VALUES (1, 'a'), (2, 'b')")
    run2 = _run()
    assert run2.status == RunStatus.SUCCEEDED, run2.error_message
    assert _dst_rows() == [(1, "a"), (2, "b")]

    with src.cursor() as cur:
        cur.execute("UPDATE src.items SET name = 'B' WHERE id = 2")
        cur.execute("DELETE FROM src.items WHERE id = 1")
    run3 = _run()
    assert run3.status == RunStatus.SUCCEEDED, run3.error_message
    assert _dst_rows() == [(2, "B")]

    src.close()
    assert run3.checkpoint_data["lsn"] >= run2.checkpoint_data["lsn"]


# #192: a CDC delete marks the row under SOFT_DELETE, and the row coming back clears the mark.
def test_cdc_soft_delete_end_to_end(cdc_pg_config, session, tenant):
    src = psycopg2.connect(**cdc_pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, name text)")
        cur.execute("INSERT INTO src.items VALUES (1, 'a'), (2, 'b')")

    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="postgres",
        config={**cdc_pg_config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**cdc_pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="cdc-soft",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="items",
        read_strategy=ReadStrategy.CDC,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.SOFT_DELETE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()

    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(PostgresDestination)
    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)

    def _run():
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.CLAIMED,
            claim_token=uuid.uuid4(),
            queued_at=datetime.now(timezone.utc),
            worker_id="w0",
        )
        session.add(run)
        session.commit()
        session.add(RunClaim(run_id=run.id, worker_id="w0"))
        session.commit()
        executor.execute(run.id)
        session.refresh(run)
        assert run.status == RunStatus.SUCCEEDED, run.error_message
        return run

    def _dst_rows():
        check = psycopg2.connect(**cdc_pg_config)
        with check.cursor() as cur:
            cur.execute("SELECT id, name, _deleted_at IS NOT NULL FROM dst.items ORDER BY id")
            rows = cur.fetchall()
        check.close()
        return rows

    _run()  # the snapshot
    assert _dst_rows() == [(1, "a", False), (2, "b", False)]

    with src.cursor() as cur:
        cur.execute("DELETE FROM src.items WHERE id = 1")
        cur.execute("UPDATE src.items SET name = 'B' WHERE id = 2")
    run = _run()
    assert _dst_rows() == [(1, "a", True), (2, "B", False)]
    assert run.records_deleted == 1

    with src.cursor() as cur:
        cur.execute("INSERT INTO src.items VALUES (1, 'a2')")
        cur.execute("TRUNCATE src.items")
        cur.execute("INSERT INTO src.items VALUES (3, 'c')")
    _run()
    # The insert before the truncate is cut off by it, as under HARD_DELETE.
    assert _dst_rows() == [(1, "a", True), (2, "B", True), (3, "c", False)]
    src.close()


def test_array_types_through_discover_end_to_end(pg_config, session, tenant):
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.things (id int PRIMARY KEY, tags text[], nums int[], doc jsonb, blob bytea)")
        cur.execute(
            "INSERT INTO src.things VALUES "
            "(1, ARRAY['a,b', 'x\"y'], ARRAY[1,2,3], '{\"k\": [1, 2]}', '\\x00ff'), "
            "(2, NULL, NULL, NULL, NULL)"
        )
    src.close()

    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="postgres",
        config={**pg_config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="e2e-arrays",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="things",
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.CLAIMED,
        claim_token=uuid.uuid4(),
        queued_at=datetime.now(timezone.utc),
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

    check = psycopg2.connect(**pg_config)
    with check.cursor() as cur:
        # discover -> prepare must build real array/jsonb/bytea columns, not text.
        cur.execute(
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'dst' AND c.relname = 'things' AND a.attnum > 0"
        )
        types = dict(cur.fetchall())
        cur.execute("SELECT id, tags, nums, doc, blob FROM dst.things ORDER BY id")
        rows = cur.fetchall()
    check.close()

    assert types["tags"] == "text[]"
    assert types["nums"] == "integer[]"
    assert types["doc"] == "jsonb"
    assert types["blob"] == "bytea"

    rid, tags, nums, doc, blob = rows[0]
    assert rid == 1
    assert tags == ["a,b", 'x"y']
    assert nums == [1, 2, 3]
    assert doc == {"k": [1, 2]}
    assert bytes(blob) == b"\x00\xff"
    assert rows[1] == (2, None, None, None, None)


def test_cdc_bootstrap_backfills_existing_rows_end_to_end(cdc_pg_config, session, tenant):
    src = psycopg2.connect(**cdc_pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, name text)")
        cur.execute("INSERT INTO src.items VALUES (1, 'a'), (2, 'b')")  # pre-existing

    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="postgres",
        config={**cdc_pg_config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**cdc_pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="cdc-bootstrap",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="items",
        read_strategy=ReadStrategy.CDC,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()

    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(PostgresDestination)
    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)

    def _run():
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.CLAIMED,
            claim_token=uuid.uuid4(),
            queued_at=datetime.now(timezone.utc),
            worker_id="w0",
        )
        session.add(run)
        session.commit()
        session.add(RunClaim(run_id=run.id, worker_id="w0"))
        session.commit()
        executor.execute(run.id)
        session.refresh(run)
        return run

    def _dst_rows():
        check = psycopg2.connect(**cdc_pg_config)
        with check.cursor() as cur:
            cur.execute("SELECT id, name FROM dst.items ORDER BY id")
            rows = cur.fetchall()
        check.close()
        return rows

    run1 = _run()  # bootstrap: backfills the pre-existing rows
    assert run1.status == RunStatus.SUCCEEDED, run1.error_message
    assert _dst_rows() == [(1, "a"), (2, "b")]

    with src.cursor() as cur:
        cur.execute("INSERT INTO src.items VALUES (3, 'c')")
    run2 = _run()  # streams the new change only
    assert run2.status == RunStatus.SUCCEEDED, run2.error_message
    assert _dst_rows() == [(1, "a"), (2, "b"), (3, "c")]
    src.close()


def test_cdc_recovers_from_a_lost_slot_end_to_end(cdc_pg_config, session, tenant):
    # C-04: dst ended [1, 3] against src [1, 2, 3] with every run SUCCEEDED. The gap also
    # holds a delete, which a re-snapshot (upserts only) can't see without delete detection.
    src = psycopg2.connect(**cdc_pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, name text)")
        cur.execute("INSERT INTO src.items VALUES (1, 'a'), (2, 'b')")

    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="postgres",
        config={**cdc_pg_config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**cdc_pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="cdc-slot-lost",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="items",
        read_strategy=ReadStrategy.CDC,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.HARD_DELETE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()

    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(PostgresDestination)
    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)

    def _run():
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.CLAIMED,
            claim_token=uuid.uuid4(),
            queued_at=datetime.now(timezone.utc),
            worker_id="w0",
        )
        session.add(run)
        session.commit()
        session.add(RunClaim(run_id=run.id, worker_id="w0"))
        session.commit()
        executor.execute(run.id)
        session.refresh(run)
        assert run.status == RunStatus.SUCCEEDED, run.error_message
        return run

    def _rows(schema):
        check = psycopg2.connect(**cdc_pg_config)
        with check.cursor() as cur:
            cur.execute(f"SELECT id, name FROM {schema}.items ORDER BY id")
            rows = cur.fetchall()
        check.close()
        return rows

    _run()
    assert _rows("dst") == [(1, "a"), (2, "b")]

    with src.cursor() as cur:
        cur.execute(f"SELECT pg_drop_replication_slot('dr_slot_{pipeline.id.hex}')")
        cur.execute("DELETE FROM src.items WHERE id = 1")
        cur.execute("INSERT INTO src.items VALUES (3, 'c')")
    _run()
    assert _rows("dst") == _rows("src") == [(2, "b"), (3, "c")]

    with src.cursor() as cur:
        cur.execute("INSERT INTO src.items VALUES (4, 'd')")
    _run()
    assert _rows("dst") == _rows("src")
    src.close()


def test_cdc_update_keeps_unchanged_toasted_columns_end_to_end(cdc_pg_config, session, tenant):
    # C-05 through real wal2json: an UPDATE that doesn't touch the large column omits it.
    src = psycopg2.connect(**cdc_pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, big text, flag int)")

    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="postgres",
        config={**cdc_pg_config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**cdc_pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="cdc-toast",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="items",
        read_strategy=ReadStrategy.CDC,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.HARD_DELETE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(PostgresDestination)
    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)

    def _run():
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.CLAIMED,
            claim_token=uuid.uuid4(),
            queued_at=datetime.now(timezone.utc),
            worker_id="w0",
        )
        session.add(run)
        session.commit()
        session.add(RunClaim(run_id=run.id, worker_id="w0"))
        session.commit()
        executor.execute(run.id)
        session.refresh(run)
        assert run.status == RunStatus.SUCCEEDED, run.error_message

    def _rows(schema):
        check = psycopg2.connect(**cdc_pg_config)
        with check.cursor() as cur:
            cur.execute(f"SELECT id, md5(big), length(big), flag FROM {schema}.items ORDER BY id")
            rows = cur.fetchall()
        check.close()
        return rows

    _run()  # bootstrap (empty) creates the slot
    with src.cursor() as cur:
        # md5 output barely compresses, so ~12.8 KB is stored out of line (TOASTed).
        cur.execute("INSERT INTO src.items SELECT 1, string_agg(md5(g::text), ''), 0 FROM generate_series(1, 400) g")
    _run()
    with src.cursor() as cur:
        cur.execute("UPDATE src.items SET flag = 1 WHERE id = 1")
    _run()
    assert _rows("dst") == _rows("src")
    assert _rows("dst")[0][2] == 12800
    src.close()


def _pipeline(session, tenant, config, read_strategy, name, stream="docs", delete_strategy=DeleteStrategy.IGNORE):
    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"src-{name}",
        connector="postgres",
        config={**config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"dst-{name}",
        connector="postgres",
        config={**config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=name,
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream=stream,
        read_strategy=read_strategy,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=delete_strategy,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(PostgresDestination)
    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)

    def run(expect=RunStatus.SUCCEEDED):
        r = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.CLAIMED,
            claim_token=uuid.uuid4(),
            queued_at=datetime.now(timezone.utc),
            worker_id="w0",
        )
        session.add(r)
        session.commit()
        session.add(RunClaim(run_id=r.id, worker_id="w0"))
        session.commit()
        executor.execute(r.id)
        session.refresh(r)
        assert r.status == expect, r.error_message
        return r

    return run


_JSON_ROWS = (
    '(1, \'{"x": 12345678901234567890.123456789, "s": "a"}\', \'{"b" :  2}\', '
    "ARRAY['{\"k\": \"v\"}'::jsonb, '[1, 2]'::jsonb]), "
    "(2, '\"hello\"', '\"s\"', NULL)"
)


def _json_text(config, schema):
    check = psycopg2.connect(**config)
    with check.cursor() as cur:
        cur.execute(f"SELECT id, doc::text, jsonb_typeof(doc), raw::text, docs::text FROM {schema}.docs ORDER BY id")
        rows = cur.fetchall()
    check.close()
    return rows


def test_json_values_round_trip_full_load_end_to_end(pg_config, session, tenant):
    _exec_sql = psycopg2.connect(**pg_config)
    _exec_sql.autocommit = True
    with _exec_sql.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.docs (id int PRIMARY KEY, doc jsonb, raw json, docs jsonb[])")
        cur.execute(f"INSERT INTO src.docs VALUES {_JSON_ROWS}")
    _exec_sql.close()

    _pipeline(session, tenant, pg_config, ReadStrategy.FULL_LOAD, "json-full")()
    assert _json_text(pg_config, "dst") == _json_text(pg_config, "src")


def test_json_values_round_trip_cdc_end_to_end(cdc_pg_config, session, tenant):
    # C-06: streamed json/jsonb arrived as text and was json.dumps'ed again, so the final
    # table held JSON strings ("{\"a\": 1}") where the snapshot path held objects.
    src = psycopg2.connect(**cdc_pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.docs (id int PRIMARY KEY, doc jsonb, raw json, docs jsonb[])")
    run = _pipeline(session, tenant, cdc_pg_config, ReadStrategy.CDC, "json-cdc")
    run()  # bootstrap
    with src.cursor() as cur:
        cur.execute(f"INSERT INTO src.docs VALUES {_JSON_ROWS}")
    run()
    with src.cursor() as cur:
        cur.execute("UPDATE src.docs SET doc = '{\"y\": [true, null]}' WHERE id = 1")
    run()
    src.close()
    assert _json_text(cdc_pg_config, "dst") == _json_text(cdc_pg_config, "src")
    assert _json_text(cdc_pg_config, "dst")[0][2] == "object"


def test_cdc_numeric_values_keep_their_precision_end_to_end(cdc_pg_config, session, tenant):
    # H-01: wal2json sends numerics as bare JSON numbers and json.loads made them floats, so
    # numeric(38,10) 12345678901234567.0123456789 landed as 12345678901234568.0000000000.
    src = psycopg2.connect(**cdc_pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute(
            "CREATE TABLE src.nums (id int PRIMARY KEY, n numeric(38,10), d double precision, r real, b bigint)"
        )
    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="postgres",
        config={**cdc_pg_config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**cdc_pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="cdc-numeric",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="nums",
        read_strategy=ReadStrategy.CDC,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(PostgresDestination)
    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)

    def _run():
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.CLAIMED,
            claim_token=uuid.uuid4(),
            queued_at=datetime.now(timezone.utc),
            worker_id="w0",
        )
        session.add(run)
        session.commit()
        session.add(RunClaim(run_id=run.id, worker_id="w0"))
        session.commit()
        executor.execute(run.id)
        session.refresh(run)
        assert run.status == RunStatus.SUCCEEDED, run.error_message

    def _rows(schema):
        check = psycopg2.connect(**cdc_pg_config)
        with check.cursor() as cur:
            cur.execute(f"SELECT id, n::text, d::text, r::text, b::text FROM {schema}.nums ORDER BY id")
            rows = cur.fetchall()
        check.close()
        return rows

    _run()  # bootstrap creates the slot
    with src.cursor() as cur:
        cur.execute(
            "INSERT INTO src.nums VALUES "
            "(1, 12345678901234567.0123456789, 0.1, 0.1, 9223372036854775807), "
            "(2, -0.0000000001, 1e300, 3.4e38, -9223372036854775808), "
            "(3, 'NaN', 'Infinity', '-Infinity', 0)"
        )
    _run()
    assert _rows("dst") == _rows("src")
    src.close()


def _ids(config, schema, table="items"):
    check = psycopg2.connect(**config)
    with check.cursor() as cur:
        cur.execute(f"SELECT id, name FROM {schema}.{table} ORDER BY id")
        rows = cur.fetchall()
    check.close()
    return rows


@pytest.mark.parametrize("identity", ["DEFAULT", "FULL"])
@pytest.mark.parametrize("delete_strategy", [DeleteStrategy.HARD_DELETE, DeleteStrategy.IGNORE])
def test_cdc_key_change_keeps_unchanged_toasted_columns_end_to_end(
    cdc_pg_config, session, tenant, delete_strategy, identity
):
    # A key-changing UPDATE that doesn't touch the large column omits it, and the old key's
    # DELETE carries only the key. Nothing in the batch sent the value and the new key has no
    # final row, so the column was written as NULL while the run reported SUCCEEDED.
    src = psycopg2.connect(**cdc_pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, big text, flag int)")
        cur.execute(f"ALTER TABLE src.items REPLICA IDENTITY {identity}")
    run = _pipeline(
        session,
        tenant,
        cdc_pg_config,
        ReadStrategy.CDC,
        "cdc-key-toast",
        stream="items",
        delete_strategy=delete_strategy,
    )
    run()
    with src.cursor() as cur:
        cur.execute("INSERT INTO src.items SELECT 1, string_agg(md5(g::text), ''), 0 FROM generate_series(1, 400) g")
    run()
    with src.cursor() as cur:
        cur.execute("UPDATE src.items SET id = 2, flag = 1 WHERE id = 1")
    run()

    def rows(schema):
        check = psycopg2.connect(**cdc_pg_config)
        with check.cursor() as cur:
            cur.execute(f"SELECT id, md5(big), length(big), flag FROM {schema}.items ORDER BY id")
            out = cur.fetchall()
        check.close()
        return out

    new_key = [r for r in rows("dst") if r[0] == 2]
    assert new_key == [r for r in rows("src") if r[0] == 2]
    assert new_key[0][2] == 12800
    src.close()


def test_cdc_primary_key_change_moves_the_row_end_to_end(cdc_pg_config, session, tenant):
    # H-02: the old key's row stayed behind (dst [1, 10] for src [10]), because a key-changing
    # UPDATE's old key arrives only in wal2json's "identity", which was ignored.
    src = psycopg2.connect(**cdc_pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, name text)")
        cur.execute("INSERT INTO src.items VALUES (1, 'a'), (2, 'b')")
    run = _pipeline(
        session,
        tenant,
        cdc_pg_config,
        ReadStrategy.CDC,
        "cdc-pk-change",
        stream="items",
        delete_strategy=DeleteStrategy.HARD_DELETE,
    )
    run()
    with src.cursor() as cur:
        cur.execute("UPDATE src.items SET id = 10 WHERE id = 1")
        cur.execute("BEGIN")
        cur.execute("UPDATE src.items SET id = 20 WHERE id = 2")
        cur.execute("UPDATE src.items SET id = 30, name = 'c' WHERE id = 20")  # chained in one txn
        cur.execute("COMMIT")
    run()
    src.close()
    assert _ids(cdc_pg_config, "dst") == _ids(cdc_pg_config, "src") == [(10, "a"), (30, "c")]


def test_cdc_primary_key_change_under_replica_identity_full(cdc_pg_config, session, tenant):
    # FULL sends "identity" on every UPDATE; an unchanged key must not lose the row.
    src = psycopg2.connect(**cdc_pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, name text)")
        cur.execute("ALTER TABLE src.items REPLICA IDENTITY FULL")
        cur.execute("INSERT INTO src.items VALUES (1, 'a'), (2, 'b')")
    run = _pipeline(
        session,
        tenant,
        cdc_pg_config,
        ReadStrategy.CDC,
        "cdc-pk-full",
        stream="items",
        delete_strategy=DeleteStrategy.HARD_DELETE,
    )
    run()
    with src.cursor() as cur:
        cur.execute("UPDATE src.items SET name = 'a2' WHERE id = 1")
        cur.execute("UPDATE src.items SET id = 20 WHERE id = 2")
    run()
    src.close()
    assert _ids(cdc_pg_config, "dst") == _ids(cdc_pg_config, "src") == [(1, "a2"), (20, "b")]


def test_cdc_key_change_follows_the_pipeline_s_key_not_the_table_s_end_to_end(cdc_pg_config, session, tenant):
    # #260: a key change is decided on the pipeline's key, which the executor hands the source.
    # Here that is email, not the table's primary key: a changed id is the same row, updated,
    # and a changed email leaves its old key, whose row must go.
    src = psycopg2.connect(**cdc_pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.users (id int PRIMARY KEY, email text UNIQUE NOT NULL, name text)")
        cur.execute("ALTER TABLE src.users REPLICA IDENTITY FULL")
        cur.execute("INSERT INTO src.users VALUES (1, 'a@x', 'a'), (2, 'b@x', 'b'), (3, 'c@x', 'c')")
    run = _pipeline(
        session,
        tenant,
        cdc_pg_config,
        ReadStrategy.CDC,
        "cdc-own-key",
        stream="users",
        delete_strategy=DeleteStrategy.HARD_DELETE,
    )
    pipeline = session.scalars(sa.select(Pipeline).where(Pipeline.name == "cdc-own-key")).one()
    pipeline.primary_key_columns = ["email"]
    session.commit()
    run()
    with src.cursor() as cur:
        cur.execute("UPDATE src.users SET id = 10 WHERE email = 'a@x'")
        cur.execute("UPDATE src.users SET email = 'b2@x' WHERE id = 2")
        cur.execute("UPDATE src.users SET name = 'c2' WHERE id = 3")
    run()
    src.close()

    rows = {}
    check = psycopg2.connect(**cdc_pg_config)
    with check.cursor() as cur:
        for schema in ("src", "dst"):
            cur.execute(f"SELECT id, email, name FROM {schema}.users ORDER BY email")
            rows[schema] = cur.fetchall()
    check.close()
    assert rows["dst"] == rows["src"] == [(10, "a@x", "a"), (2, "b2@x", "b"), (3, "c@x", "c2")]


def test_cdc_rejects_a_primary_key_outside_the_replica_identity_end_to_end(cdc_pg_config, session, tenant):
    # H-03: pipeline PK [email] on a table whose replica identity is its PK (id). DELETE
    # events carry only {id}, so deletes never matched and the run still SUCCEEDED.
    src = psycopg2.connect(**cdc_pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.users (id int PRIMARY KEY, email text UNIQUE NOT NULL)")
    run = _pipeline(
        session,
        tenant,
        cdc_pg_config,
        ReadStrategy.CDC,
        "cdc-identity",
        stream="users",
        delete_strategy=DeleteStrategy.HARD_DELETE,
    )
    pipeline = session.scalars(sa.select(Pipeline).where(Pipeline.name == "cdc-identity")).one()
    pipeline.primary_key_columns = ["email"]
    session.commit()
    run_row = run(expect=RunStatus.CONFIG_ERROR)
    assert "replica identity" in run_row.error_message

    with src.cursor() as cur:
        cur.execute("ALTER TABLE src.users REPLICA IDENTITY FULL")
        cur.execute("INSERT INTO src.users VALUES (1, 'a@x'), (2, 'b@x')")
    run()
    with src.cursor() as cur:
        cur.execute("DELETE FROM src.users WHERE id = 1")
    run()
    src.close()
    check = psycopg2.connect(**cdc_pg_config)
    with check.cursor() as cur:
        cur.execute("SELECT email FROM dst.users ORDER BY email")
        assert cur.fetchall() == [("b@x",)]
    check.close()


def test_cdc_truncate_end_to_end(cdc_pg_config, session, tenant):
    src = psycopg2.connect(**cdc_pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, name text)")
        cur.execute("INSERT INTO src.items VALUES (1, 'a'), (2, 'b')")
    run = _pipeline(
        session,
        tenant,
        cdc_pg_config,
        ReadStrategy.CDC,
        "cdc-truncate",
        stream="items",
        delete_strategy=DeleteStrategy.HARD_DELETE,
    )
    run()
    with src.cursor() as cur:
        cur.execute("INSERT INTO src.items VALUES (3, 'c')")
        cur.execute("TRUNCATE src.items")
        cur.execute("INSERT INTO src.items VALUES (4, 'd')")
    run()
    src.close()
    assert _ids(cdc_pg_config, "dst") == _ids(cdc_pg_config, "src") == [(4, "d")]


def test_incremental_date_and_numeric_cursors_end_to_end(pg_config, session, tenant):
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.days (id int PRIMARY KEY, name text, d date)")
        cur.execute("CREATE TABLE src.vers (id int PRIMARY KEY, name text, v numeric(30,10))")
        cur.execute("INSERT INTO src.days VALUES (1, 'a', '2026-01-01'), (2, 'b', '2026-01-02')")
        cur.execute("INSERT INTO src.vers VALUES (1, 'a', 1.5), (2, 'b', 12345678901234567.0123456789)")
    for stream, column, extra in (
        ("days", "d", "(3, 'c', '2026-01-03')"),
        ("vers", "v", "(3, 'c', 12345678901234567.0123456790)"),
    ):
        run = _pipeline(session, tenant, pg_config, ReadStrategy.INCREMENTAL, f"inc-{stream}", stream=stream)
        pipeline = session.scalars(sa.select(Pipeline).where(Pipeline.name == f"inc-{stream}")).one()
        pipeline.read_config = {"cursor_column": column}
        session.commit()
        first = run()
        assert first.records_extracted == 2
        with src.cursor() as cur:
            cur.execute(f"INSERT INTO src.{stream} VALUES {extra}")
        second = run()
        assert second.records_extracted == 2, "watermark must round-trip: re-read row 2 and new row 3"
        assert _ids(pg_config, "dst", stream) == _ids(pg_config, "src", stream)
    src.close()


def test_untrustworthy_unique_keys_are_config_errors_end_to_end(pg_config, session, tenant):
    # H-09 through the executor: both used to pass validation; one silently collapsed
    # distinct rows, the other FAILED and retried forever on NotNullViolation.
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.dup (id int, name text)")
        cur.execute("INSERT INTO src.dup VALUES (1, 'first'), (1, 'second')")
        try:
            cur.execute("CREATE UNIQUE INDEX CONCURRENTLY dup_id ON src.dup (id)")
        except psycopg2.errors.UniqueViolation:
            pass  # leaves an INVALID index behind
        cur.execute("CREATE TABLE src.nul (id int UNIQUE, name text)")
        cur.execute("INSERT INTO src.nul VALUES (NULL, 'a'), (NULL, 'b'), (1, 'c')")
    src.close()
    for stream, expected in (("dup", "no unique key"), ("nul", "allow NULL")):
        run = _pipeline(session, tenant, pg_config, ReadStrategy.FULL_LOAD, f"pk-{stream}", stream=stream)
        assert expected in run(expect=RunStatus.CONFIG_ERROR).error_message


def test_a_qualified_stream_never_writes_outside_the_destination_schema(pg_config, session, tenant):
    # H-10: stream "src.cust" made the destination write src.cust, ignoring its configured
    # schema. With source and destination in one database (the compose demo) that was the
    # source table itself: it gained _extracted_at/_deleted_at, and REPLACE would truncate it.
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.cust (id int PRIMARY KEY, v text)")
        cur.execute("INSERT INTO src.cust VALUES (1, 'a')")
    run = _pipeline(session, tenant, pg_config, ReadStrategy.FULL_LOAD, "qualified", stream="src.cust")
    assert "not found" in run(expect=RunStatus.CONFIG_ERROR).error_message
    with src.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'src' AND table_name = 'cust' ORDER BY ordinal_position"
        )
        assert [c for (c,) in cur.fetchall()] == ["id", "v"]
    src.close()


def test_a_dotted_table_name_runs_end_to_end(pg_config, session, tenant):
    # list_streams offers "my.table"; splitting it on the dot made discover() find nothing.
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute('CREATE TABLE src."my.table" (id int PRIMARY KEY, name text)')
        cur.execute("INSERT INTO src.\"my.table\" VALUES (1, 'a')")
    src.close()
    run = _pipeline(session, tenant, pg_config, ReadStrategy.FULL_LOAD, "dotted", stream="my.table")
    run()
    check = psycopg2.connect(**pg_config)
    with check.cursor() as cur:
        cur.execute('SELECT id, name FROM dst."my.table"')
        assert cur.fetchall() == [(1, "a")]
    check.close()


def test_incremental_picks_up_rows_with_a_null_cursor_end_to_end(pg_config, session, tenant):
    # M-12: WHERE c >= :watermark excludes NULL, so after the first run a row whose cursor
    # was NULL was never synced, and every run still reported SUCCEEDED.
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, name text, c int)")
        cur.execute("INSERT INTO src.items VALUES (1, 'a', 10)")
    run = _pipeline(session, tenant, pg_config, ReadStrategy.INCREMENTAL, "inc-null", stream="items")
    pipeline = session.scalars(sa.select(Pipeline).where(Pipeline.name == "inc-null")).one()
    pipeline.read_config = {"cursor_column": "c"}
    session.commit()
    run()
    with src.cursor() as cur:
        cur.execute("INSERT INTO src.items VALUES (2, 'b', NULL), (3, 'c', 20)")
    second = run()
    assert second.checkpoint_data["cursor_value"] == 20
    with src.cursor() as cur:
        cur.execute("UPDATE src.items SET name = 'b2' WHERE id = 2")
    run()
    src.close()
    assert _ids(pg_config, "dst") == _ids(pg_config, "src") == [(1, "a"), (2, "b2"), (3, "c")]


def test_values_python_cannot_represent_round_trip_end_to_end(pg_config, session, tenant):
    # M-15: psycopg2's conversions lost data on the snapshot path: interval '1 mon' became
    # '30 days', 'infinity' became 9999-12-31 23:59:59.999999, and a BC date raised
    # ValueError (year out of range) on every run.
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute(
            "CREATE TABLE src.odd (id int PRIMARY KEY, iv interval, ts timestamp, tz timestamptz, "
            "d date, ivs interval[], ds date[])"
        )
        cur.execute(
            "INSERT INTO src.odd VALUES "
            "(1, '1 mon 2 days 03:04:05', 'infinity', '-infinity', '0044-03-15 BC', "
            "ARRAY['1 year'::interval, '-1 mon'], ARRAY['infinity'::date, '2026-01-01']), "
            "(2, NULL, '2026-01-02 03:04:05.123456', '2026-01-02 03:04:05+00', '2026-01-02', NULL, NULL)"
        )
    src.close()
    _pipeline(session, tenant, pg_config, ReadStrategy.FULL_LOAD, "odd-values", stream="odd")()
    check = psycopg2.connect(**pg_config)
    with check.cursor() as cur:
        rows = {}
        for schema in ("src", "dst"):
            cur.execute(
                f"SELECT id, iv::text, ts::text, tz::text, d::text, ivs::text, ds::text FROM {schema}.odd ORDER BY id"
            )
            rows[schema] = cur.fetchall()
    check.close()
    assert rows["dst"] == rows["src"]


def test_ranges_and_a_time_of_24_round_trip_end_to_end(pg_config, session, tenant):
    # #326: psycopg2 parsed a range into its own object, stored as Python renders it (an open
    # bound as the word None, which no range type parses back), and a time of 24:00:00, which
    # datetime.time can't hold, arrived as 00:00:00.
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute(
            "CREATE TABLE src.spans (id int PRIMARY KEY, i int4range, b int8range, n numrange, d daterange, "
            "ts tsrange, tz tstzrange, ia int4range[], t time, ttz timetz, ta time[])"
        )
        cur.execute(
            "INSERT INTO src.spans VALUES "
            "(1, '[1,)', '(,5]', '(1.5,2.5]', '[2020-01-01,)', '[2020-01-01 00:00,2020-02-01 00:00)', "
            "'[2020-01-01 00:00+00,2020-02-01 00:00+00)', ARRAY['[1,5)'::int4range, 'empty'], "
            "'24:00:00', '24:00:00+00', ARRAY['24:00:00'::time, '09:30:00']), "
            "(2, 'empty', NULL, NULL, NULL, NULL, NULL, NULL, '09:30:00.5', '09:30:00+02', NULL)"
        )
    src.close()
    _pipeline(session, tenant, pg_config, ReadStrategy.FULL_LOAD, "spans", stream="spans")()
    check = psycopg2.connect(**pg_config)
    with check.cursor() as cur:
        rows = {}
        for schema in ("src", "dst"):
            cur.execute(
                "SELECT id, i::text, b::text, n::text, d::text, ts::text, tz::text, ia::text, t::text, "
                f"ttz::text, ta::text FROM {schema}.spans ORDER BY id"
            )
            rows[schema] = cur.fetchall()
    check.close()
    assert rows["dst"] == rows["src"]
    assert rows["dst"][0][1:3] == ("[1,)", "(,6)") and rows["dst"][0][8] == "24:00:00"


def test_dates_beyond_year_9999_round_trip_end_to_end(pg_config, session, tenant):
    # Postgres allows years up to 5874897 AD but datetime stops at 9999: psycopg2 raised
    # ValueError (year out of range) mid-fetch, so the table failed on every run.
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.far (id int PRIMARY KEY, d date, ts timestamp, tz timestamptz, ds date[])")
        cur.execute(
            "INSERT INTO src.far VALUES "
            "(1, '12000-01-01', '12000-06-07 08:09:10.123456', '12000-06-07 08:09:10+00', "
            "ARRAY['12000-01-01'::date, '2026-01-01']), "
            "(2, '2026-01-02', '2026-01-02 03:04:05', '2026-01-02 03:04:05+00', NULL)"
        )
    src.close()
    _pipeline(session, tenant, pg_config, ReadStrategy.FULL_LOAD, "far-dates", stream="far")()
    check = psycopg2.connect(**pg_config)
    with check.cursor() as cur:
        rows = {}
        for schema in ("src", "dst"):
            cur.execute(f"SELECT id, d::text, ts::text, tz::text, ds::text FROM {schema}.far ORDER BY id")
            rows[schema] = cur.fetchall()
    check.close()
    assert rows["dst"] == rows["src"]


def test_an_infinite_cursor_value_never_becomes_the_watermark(pg_config, session, tenant):
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, name text, c timestamptz)")
        cur.execute("INSERT INTO src.items VALUES (1, 'a', '2026-01-01T00:00:00+00'), (2, 'b', 'infinity')")
    src.close()
    run = _pipeline(session, tenant, pg_config, ReadStrategy.INCREMENTAL, "inc-inf", stream="items")
    pipeline = session.scalars(sa.select(Pipeline).where(Pipeline.name == "inc-inf")).one()
    pipeline.read_config = {"cursor_column": "c"}
    session.commit()
    first = run()
    assert first.checkpoint_data["cursor_value"] == "2026-01-01T00:00:00+00:00"
    assert _ids(pg_config, "dst") == [(1, "a"), (2, "b")]


@pytest.mark.parametrize("write_mode, re_read", [(WriteMode.MERGE, 2), (WriteMode.APPEND, 1)])
@pytest.mark.parametrize(
    "column_type, values, watermarks",
    [
        ("date", ("'2026-01-01'", "'2026-01-02'", "'2026-01-03'"), ("2026-01-02", "2026-01-03")),
        (
            "timestamp",
            ("'2026-01-01 00:00'", "'2026-01-02 00:00:00.5'", "'2026-01-03 00:00'"),
            ("2026-01-02T00:00:00.500000", "2026-01-03T00:00:00"),
        ),
        ("numeric(10,2)", ("1.50", "2.25", "3.00"), ("2.25", "3.00")),
        ("bigint", ("10", "20", "30"), (20, 30)),
        ("text", ("'a'", "'b'", "'c'"), ("b", "c")),
        (
            "uuid",
            tuple(f"'00000000-0000-0000-0000-00000000000{i}'" for i in (1, 2, 3)),
            ("00000000-0000-0000-0000-000000000002", "00000000-0000-0000-0000-000000000003"),
        ),
    ],
)
def test_incremental_watermark_round_trips_end_to_end(
    pg_config, session, tenant, column_type, values, watermarks, write_mode, re_read
):
    # L-22: executor tests used mocks, so no test stored a real cursor type and read it
    # back; date and numeric cursors crashed at the commit after the merge (H-06).
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute(f"CREATE TABLE src.items (id int PRIMARY KEY, c {column_type})")
        cur.execute(f"INSERT INTO src.items VALUES (1, {values[0]}), (2, {values[1]})")
    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="postgres",
        config={**pg_config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**pg_config, "schema": "dst"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="wm-e2e",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="items",
        read_strategy=ReadStrategy.INCREMENTAL,
        primary_key_columns=["id"],
        write_mode=write_mode,
        delete_strategy=DeleteStrategy.IGNORE,
        read_config={"cursor_column": "c"},
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(PostgresDestination)
    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)

    def _run():
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.id,
            status=RunStatus.CLAIMED,
            claim_token=uuid.uuid4(),
            queued_at=datetime.now(timezone.utc),
            worker_id="w0",
        )
        session.add(run)
        session.commit()
        session.add(RunClaim(run_id=run.id, worker_id="w0"))
        session.commit()
        executor.execute(run.id)
        session.refresh(run)
        return run

    run1 = _run()
    assert run1.status == RunStatus.SUCCEEDED, run1.error_message
    assert run1.checkpoint_data["cursor_value"] == watermarks[0]
    with src.cursor() as cur:
        cur.execute(f"INSERT INTO src.items VALUES (3, {values[2]})")
    src.close()

    run2 = _run()
    assert run2.status == RunStatus.SUCCEEDED, run2.error_message
    assert run2.records_extracted == re_read
    assert run2.checkpoint_data["cursor_value"] == watermarks[1]
    check = psycopg2.connect(**pg_config)
    with check.cursor() as cur:
        cur.execute("SELECT id FROM dst.items ORDER BY id")
        assert [r[0] for r in cur.fetchall()] == [1, 2, 3]
    check.close()


def _run_pipeline(
    session, tenant, source_config, dest_config, *, stream, read_config=None, target_config=None, name="target-e2e"
):
    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"{name}-src",
        connector="postgres",
        config=source_config,
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"{name}-dst",
        connector="postgres",
        config=dest_config,
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=name,
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream=stream,
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        read_config=read_config,
        target_config=target_config,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    run = PipelineRun(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        pipeline_id=pipeline.id,
        status=RunStatus.CLAIMED,
        claim_token=uuid.uuid4(),
        queued_at=datetime.now(timezone.utc),
        worker_id="w0",
    )
    session.add(run)
    session.commit()
    session.add(RunClaim(run_id=run.id, worker_id="w0"))
    session.commit()
    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(PostgresDestination)
    RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100).execute(run.id)
    session.refresh(run)
    return run


def _scalar_rows(config, sql):
    conn = psycopg2.connect(**config)
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()
    finally:
        conn.close()


def _create_namespace(config, name):
    dst = PostgresDestination()
    dst.connect(config)
    try:
        dst.create_namespace(name)
    finally:
        dst.close()


def test_a_pipeline_writes_the_schema_and_table_it_was_given_end_to_end(pg_config, session, tenant):
    _scalar_exec = psycopg2.connect(**pg_config)
    _scalar_exec.autocommit = True
    with _scalar_exec.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE TABLE src.users (id int PRIMARY KEY, name text)")
        cur.execute("INSERT INTO src.users VALUES (1, 'Alice'), (2, 'Bob')")
    _scalar_exec.close()
    _create_namespace(pg_config, "warehouse")

    run = _run_pipeline(
        session,
        tenant,
        {**pg_config, "schema": "src"},
        dict(pg_config),
        stream="users",
        target_config={"namespace": "warehouse", "table": "people_copy"},
    )

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert _scalar_rows(pg_config, "SELECT name FROM warehouse.people_copy ORDER BY id") == [("Alice",), ("Bob",)]
    assert _scalar_rows(pg_config, "SELECT to_regclass('public.users'), to_regclass('warehouse.users')") == [
        (None, None)
    ]


def test_a_destination_schema_that_does_not_exist_ends_the_run_as_a_config_error(pg_config, session, tenant):
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE TABLE src.users (id int PRIMARY KEY)")
    conn.close()

    run = _run_pipeline(
        session,
        tenant,
        {**pg_config, "schema": "src"},
        dict(pg_config),
        stream="users",
        target_config={"namespace": "never_created"},
    )

    assert run.status == RunStatus.CONFIG_ERROR
    assert "never_created" in run.error_message and "does not exist" in run.error_message
    assert _scalar_rows(pg_config, "SELECT count(*) FROM pg_namespace WHERE nspname = 'never_created'") == [(0,)]


def test_same_named_tables_from_two_source_schemas_land_in_two_destination_schemas(pg_config, session, tenant):
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA sales; CREATE SCHEMA archive")
        cur.execute("CREATE TABLE sales.orders (id int PRIMARY KEY, total int)")
        cur.execute("CREATE TABLE archive.orders (id int PRIMARY KEY, total int)")
        cur.execute("INSERT INTO sales.orders VALUES (1, 10)")
        cur.execute("INSERT INTO archive.orders VALUES (1, 99), (2, 98)")
    conn.close()
    _create_namespace(pg_config, "dst_sales")
    _create_namespace(pg_config, "dst_archive")

    for source_schema, target_schema in (("sales", "dst_sales"), ("archive", "dst_archive")):
        run = _run_pipeline(
            session,
            tenant,
            dict(pg_config),
            dict(pg_config),
            stream="orders",
            read_config={"namespace": source_schema},
            target_config={"namespace": target_schema},
            name=f"orders-{source_schema}",
        )
        assert run.status == RunStatus.SUCCEEDED, run.error_message

    assert _scalar_rows(pg_config, "SELECT id, total FROM dst_sales.orders ORDER BY id") == [(1, 10)]
    assert _scalar_rows(pg_config, "SELECT id, total FROM dst_archive.orders ORDER BY id") == [(1, 99), (2, 98)]


def test_a_rebuilt_column_is_refilled_past_the_watermark_end_to_end(pg_config, session, tenant):
    # INCREMENTAL + APPEND is the hardest case: the watermark skips the existing rows and APPEND
    # never rewrites one, yet the rebuilt column must be filled in them, from the source.
    from ferryman.enums import TypeChangePolicy

    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.docs (id int PRIMARY KEY, code text, updated_at timestamptz)")
        cur.execute("INSERT INTO src.docs VALUES (1, 'abc', '2026-01-01'), (2, '12', '2026-01-01')")
    run = _pipeline(session, tenant, pg_config, ReadStrategy.INCREMENTAL, "rebuild")
    session.execute(
        sa.update(Pipeline)
        .where(Pipeline.name == "rebuild")
        .values(
            write_mode=WriteMode.APPEND,
            read_config={"cursor_column": "updated_at"},
            type_change=TypeChangePolicy.REBUILD,
        )
    )
    session.commit()
    run()

    with conn.cursor() as cur:
        # The source's code becomes an integer; no row's updated_at moves.
        cur.execute("ALTER TABLE src.docs DROP COLUMN code")
        cur.execute("ALTER TABLE src.docs ADD COLUMN code integer")
        cur.execute("UPDATE src.docs SET code = id * 10")
    second = run()

    kept = second.schema_changes[0]["kept_as"]
    assert second.schema_changes == [
        {
            "column": "code",
            "change": "kept_as",
            "from": "text",
            "to": "integer",
            "kept_as": kept,
        }
    ]
    with conn.cursor() as cur:
        cur.execute(f"SELECT id, code, {kept} FROM dst.docs ORDER BY id")
        assert cur.fetchall() == [(1, 10, "abc"), (2, 20, "12")]
        cur.execute(
            "SELECT col_description('dst.docs'::regclass, attnum) FROM pg_attribute "
            "WHERE attrelid = 'dst.docs'::regclass AND attname = 'code'"
        )
        assert cur.fetchone()[0] is None

    third = run()
    assert third.schema_changes is None
    assert third.records_extracted == 0
    conn.close()


def test_a_capped_backfill_runs_in_chunks_until_it_reaches_the_end_end_to_end(pg_config, session, tenant):
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, name text, c int)")
        cur.execute("INSERT INTO src.items SELECT g, 'n' || g, g / 3 FROM generate_series(1, 10) g")
        cur.execute("UPDATE src.items SET c = NULL WHERE id IN (4, 9)")
    run = _pipeline(session, tenant, pg_config, ReadStrategy.INCREMENTAL, "capped", stream="items")
    pipeline = session.scalars(sa.select(Pipeline).where(Pipeline.name == "capped")).one()
    pipeline.read_config = {"cursor_column": "c"}
    pipeline.max_rows_per_run = 4
    session.commit()

    first = run()
    assert first.records_extracted == 4
    assert first.checkpoint_data["resume"] == {"cursor": 1, "key": [5]}
    session.refresh(pipeline)
    assert pipeline.backfill["rows"] == 4
    second = run()
    assert second.checkpoint_data["resume"] == {"cursor": 3, "key": [10]}
    session.refresh(pipeline)
    assert pipeline.backfill["rows"] == 8
    last = run()
    assert last.records_extracted == 2
    assert "resume" not in last.checkpoint_data
    assert last.checkpoint_data["cursor_value"] == 3
    session.refresh(pipeline)
    assert pipeline.backfill is None
    src.close()
    assert _ids(pg_config, "dst") == _ids(pg_config, "src")


def test_removing_the_cap_inside_a_tie_skips_no_row_under_append_end_to_end(pg_config, session, tenant):
    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src; CREATE SCHEMA dst")
        cur.execute("CREATE TABLE src.items (id int PRIMARY KEY, name text, c int NOT NULL)")
        cur.execute("INSERT INTO src.items SELECT g, 'n' || g, g / 3 FROM generate_series(1, 10) g")
    run = _pipeline(session, tenant, pg_config, ReadStrategy.INCREMENTAL, "uncapped", stream="items")
    pipeline = session.scalars(sa.select(Pipeline).where(Pipeline.name == "uncapped")).one()
    pipeline.read_config = {"cursor_column": "c"}
    pipeline.write_mode = WriteMode.APPEND
    pipeline.max_rows_per_run = 4
    session.commit()

    # Ids 3, 4 and 5 share c = 1; the cap stops after 4.
    assert run().checkpoint_data["resume"] == {"cursor": 1, "key": [4]}
    pipeline.max_rows_per_run = None
    session.commit()
    run()
    src.close()
    assert _ids(pg_config, "dst") == _ids(pg_config, "src")
