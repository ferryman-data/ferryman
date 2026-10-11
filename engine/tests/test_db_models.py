import uuid
from datetime import datetime, timezone

import pytest
import sqlalchemy as sa

from dataroute.db.models.destination_config import DestinationConfig
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.db.models.source_config import SourceConfig
from dataroute.db.models.tenant import Tenant
from dataroute.enums import (
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)


def test_enum_columns_are_non_native_varchar():
    # Models must not declare native PG enum types; the migration uses String.
    assert Pipeline.__table__.c.status.type.native_enum is False
    assert Pipeline.__table__.c.read_strategy.type.native_enum is False
    assert Pipeline.__table__.c.write_mode.type.native_enum is False
    assert Pipeline.__table__.c.delete_strategy.type.native_enum is False
    assert Pipeline.__table__.c.schedule_type.type.native_enum is False
    assert PipelineRun.__table__.c.status.type.native_enum is False


def test_tenant_create(session):
    t = Tenant(id=uuid.uuid4(), name="acme")
    session.add(t)
    session.commit()
    session.refresh(t)
    assert t.name == "acme"
    assert t.created_at is not None


def test_tenant_fixture(tenant):
    assert tenant.name == "default"
    assert tenant.id is not None


def test_source_config_create(session, tenant):
    sc = SourceConfig(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="Production Postgres",
        connector="postgres",
        config={"host": "localhost", "port": 5432, "password": "kv:my-secret"},
    )
    session.add(sc)
    session.commit()
    session.refresh(sc)
    assert sc.name == "Production Postgres"
    assert sc.config["host"] == "localhost"
    assert sc.updated_at is not None


def test_destination_config_create(session, tenant):
    dc = DestinationConfig(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="Snowflake DW",
        connector="snowflake",
        config={"account": "acme", "password": "kv:sf-secret"},
    )
    session.add(dc)
    session.commit()
    session.refresh(dc)
    assert dc.connector == "snowflake"


def _make_pipeline(session, tenant, source_config, dest_config, **kwargs):
    defaults = dict(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="test-pipeline",
        source_config_id=source_config.id,
        destination_config_id=dest_config.id,
        stream="public.users",
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.SOFT_DELETE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    defaults.update(kwargs)
    p = Pipeline(**defaults)
    session.add(p)
    session.commit()
    session.refresh(p)
    return p


def test_pipeline_create(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config)
    assert p.name == "test-pipeline"
    assert p.read_strategy == ReadStrategy.FULL_LOAD
    assert p.primary_key_columns == ["id"]
    assert p.active_run_id is None
    assert p.max_retries == 3
    assert p.retry_delay_seconds == 60


def test_pipeline_active_run_id_atomic_update(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="atomic-test")
    fake_run_id = uuid.uuid4()

    # Claim: active_run_id is NULL, should succeed
    result = session.execute(
        sa.update(Pipeline)
        .where(Pipeline.id == p.id, Pipeline.active_run_id.is_(None))
        .values(active_run_id=fake_run_id)
    )
    session.commit()
    assert result.rowcount == 1

    # Second claim attempt: active_run_id is not NULL, should affect 0 rows
    result2 = session.execute(
        sa.update(Pipeline)
        .where(Pipeline.id == p.id, Pipeline.active_run_id.is_(None))
        .values(active_run_id=uuid.uuid4())
    )
    session.commit()
    assert result2.rowcount == 0


def _make_run(session, pipeline, **kwargs):
    defaults = dict(
        id=uuid.uuid4(),
        tenant_id=pipeline.tenant_id,
        pipeline_id=pipeline.id,
        status=RunStatus.QUEUED,
        queued_at=datetime.now(timezone.utc),
    )
    defaults.update(kwargs)
    r = PipelineRun(**defaults)
    session.add(r)
    session.commit()
    session.refresh(r)
    return r


def test_pipeline_run_create(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="run-create-test")
    r = _make_run(session, p)
    assert r.status == RunStatus.QUEUED
    assert r.attempt == 1
    assert r.records_extracted == 0
    assert r.checkpoint_data is None


def test_pipeline_run_scheduled_for_unique(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="pipe-unique")
    scheduled = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    # Terminal statuses, so only the scheduled_for index (not the one-active-run one) applies.
    _make_run(session, p, scheduled_for=scheduled, status=RunStatus.SUCCEEDED)

    with pytest.raises(Exception):
        _make_run(session, p, id=uuid.uuid4(), scheduled_for=scheduled, status=RunStatus.FAILED)


def test_one_active_run_per_pipeline(session, tenant, source_config, dest_config):
    # H-11: the scheduler's and the API's "no active run" checks raced each other, so a
    # pipeline could get two runs at once. The database now refuses the second.
    from sqlalchemy.exc import IntegrityError

    p = _make_pipeline(session, tenant, source_config, dest_config, name="one-active")
    _make_run(session, p, status=RunStatus.RUNNING)
    with pytest.raises(IntegrityError):
        _make_run(session, p, status=RunStatus.QUEUED)
    session.rollback()


def test_terminal_runs_do_not_count_as_active(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="history")
    for status in (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.CONFIG_ERROR):
        _make_run(session, p, status=status)
    _make_run(session, p, status=RunStatus.QUEUED)
    other = _make_pipeline(session, tenant, source_config, dest_config, name="other-pipe")
    _make_run(session, other, status=RunStatus.QUEUED)


def test_run_claim_insert(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="pipe-claim")
    r = _make_run(session, p)
    claim = RunClaim(
        run_id=r.id,
        worker_id="batch-worker-0",
        claimed_at=datetime.now(timezone.utc),
    )
    session.add(claim)
    session.commit()
    session.refresh(claim)
    assert claim.worker_id == "batch-worker-0"


def test_run_claim_unique_violation(session, tenant, source_config, dest_config):
    p = _make_pipeline(session, tenant, source_config, dest_config, name="pipe-claim2")
    r = _make_run(session, p)
    session.add(RunClaim(run_id=r.id, worker_id="worker-0", claimed_at=datetime.now(timezone.utc)))
    session.commit()

    with pytest.raises(Exception):
        session.add(RunClaim(run_id=r.id, worker_id="worker-1", claimed_at=datetime.now(timezone.utc)))
        session.flush()
