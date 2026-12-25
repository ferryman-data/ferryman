import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import sqlalchemy as sa

from ferryman.db.models.audit import AuditEvent
from ferryman.db.models.connection import Connection
from ferryman.db.models.job import Job, JobRun, SqlStepRun
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.schema_change import SchemaChangeEvent
from ferryman.enums import (
    DeleteStrategy,
    JobRunStatus,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)
from ferryman.retention import purge_audit, purge_job_runs, purge_runs
from ferryman.worker.executor import RunExecutor

NOW = datetime.now(timezone.utc)
CUTOFF = NOW - timedelta(days=90)


def _pipeline(session, tenant, name="p"):
    sc = Connection(is_source=True, id=uuid.uuid4(), tenant_id=tenant.id, name=f"s-{name}", connector="f", config={})
    dc = Connection(
        is_destination=True, id=uuid.uuid4(), tenant_id=tenant.id, name=f"d-{name}", connector="f", config={}
    )
    session.add_all([sc, dc])
    session.flush()
    p = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=name,
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="t",
        read_strategy=ReadStrategy.INCREMENTAL,
        read_config={"cursor_column": "u"},
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(p)
    session.flush()
    return p


def _run(session, pipeline, days_ago, status=RunStatus.SUCCEEDED, checkpoint=None):
    r = PipelineRun(
        id=uuid.uuid4(),
        pipeline_id=pipeline.id,
        tenant_id=pipeline.tenant_id,
        status=status,
        queued_at=NOW - timedelta(days=days_ago),
        completed_at=None if status not in (RunStatus.SUCCEEDED, RunStatus.FAILED) else NOW - timedelta(days=days_ago),
    )
    # Only when there is one, as the executor does: an explicit None is stored as JSON null,
    # which IS NOT NULL (here and in _load_checkpoint) would take for a checkpoint.
    if checkpoint is not None:
        r.checkpoint_data = checkpoint
    session.add(r)
    session.flush()
    return r.id


def _left(session, pipeline):
    return set(session.scalars(sa.select(PipelineRun.id).where(PipelineRun.pipeline_id == pipeline.id)))


def test_purges_old_runs_and_keeps_recent_ones(session, tenant):
    p = _pipeline(session, tenant)
    old = _run(session, p, 200)
    old_failed = _run(session, p, 120, RunStatus.FAILED)
    recent = _run(session, p, 30)
    latest = _run(session, p, 1)
    session.commit()

    assert purge_runs(session, CUTOFF) == 2

    assert _left(session, p) == {recent, latest}
    assert old not in _left(session, p) and old_failed not in _left(session, p)


def test_a_purged_run_leaves_its_schema_changes_without_the_run(session, tenant):
    p = _pipeline(session, tenant)
    old = _run(session, p, 200)
    recent = _run(session, p, 30)
    _run(session, p, 1)
    changes = [{"column": "c", "change": "added", "to": "text"}]
    for run_id in (old, recent):
        session.add(SchemaChangeEvent(tenant_id=tenant.id, pipeline_id=p.id, run_id=run_id, changes=changes))
    session.commit()

    assert purge_runs(session, CUTOFF) == 1

    kept = session.scalars(sa.select(SchemaChangeEvent).order_by(SchemaChangeEvent.run_id.is_(None))).all()
    assert [(e.run_id, e.changes) for e in kept] == [(recent, changes), (None, changes)]


def test_keeps_a_pipeline_s_latest_run_however_old(session, tenant):
    # The scheduler, the retry rule and "Last run" all read it: a pipeline idle for a year
    # must still know when it last ran.
    p = _pipeline(session, tenant)
    _run(session, p, 400)
    latest = _run(session, p, 300)
    session.commit()

    purge_runs(session, CUTOFF)

    assert _left(session, p) == {latest}


def test_keeps_the_run_holding_the_checkpoint_the_next_run_reads(session, tenant):
    # Purging it would make the next incremental run a full reload, silently.
    p = _pipeline(session, tenant)
    _run(session, p, 300, checkpoint={"cursor_column": "u", "cursor_value": "1"})
    holder = _run(session, p, 200, checkpoint={"cursor_column": "u", "cursor_value": "2"})
    _run(session, p, 150, RunStatus.FAILED)
    latest = _run(session, p, 100, RunStatus.FAILED)
    session.commit()
    executor = RunExecutor(session=session, registry=MagicMock(), worker_id="w")
    before = executor._load_checkpoint(p, uuid.uuid4())

    purge_runs(session, CUTOFF)

    assert _left(session, p) == {holder, latest}
    assert (
        executor._load_checkpoint(p, uuid.uuid4())
        == before
        == {
            "cursor_column": "u",
            "cursor_value": "2",
        }
    )


def test_keeps_the_latest_success_an_sla_is_measured_from(session, tenant):
    # Purged, an SLA pipeline whose runs since all failed was measured from the day it was made.
    p = _pipeline(session, tenant)
    _run(session, p, 300)
    success = _run(session, p, 200)
    _run(session, p, 150, RunStatus.FAILED)
    latest = _run(session, p, 1, RunStatus.FAILED)
    session.commit()

    purge_runs(session, CUTOFF)

    assert _left(session, p) == {success, latest}


def test_a_checkpoint_from_before_a_move_is_not_kept(session, tenant):
    # The next run doesn't read it (#161), as executor._load_checkpoint finds it, so it is purged
    # like any old run.
    p = _pipeline(session, tenant)
    _run(session, p, 300, checkpoint={"cursor_column": "u", "cursor_value": "1"})
    success = _run(session, p, 280)
    latest = _run(session, p, 200, RunStatus.FAILED)
    p.moved_at = NOW - timedelta(days=250)
    session.commit()
    executor = RunExecutor(session=session, registry=MagicMock(), worker_id="w")
    assert executor._load_checkpoint(p, uuid.uuid4()) is None

    purge_runs(session, CUTOFF)

    assert _left(session, p) == {success, latest}


def test_never_purges_an_active_run(session, tenant):
    p = _pipeline(session, tenant)
    stuck = _run(session, p, 200, RunStatus.RUNNING)
    _run(session, p, 1)
    session.commit()

    purge_runs(session, CUTOFF)

    assert stuck in _left(session, p)


def test_another_pipeline_s_newer_runs_do_not_count(session, tenant):
    a = _pipeline(session, tenant, "a")
    b = _pipeline(session, tenant, "b")
    only = _run(session, a, 200)
    _run(session, b, 1)
    session.commit()

    purge_runs(session, CUTOFF)

    assert _left(session, a) == {only}


def test_deletes_at_most_one_batch(session, tenant):
    p = _pipeline(session, tenant)
    for d in range(200, 205):
        _run(session, p, d)
    _run(session, p, 1)
    session.commit()

    assert purge_runs(session, CUTOFF, limit=2) == 2
    assert len(_left(session, p)) == 4
    assert purge_runs(session, CUTOFF, limit=10) == 3
    assert purge_runs(session, CUTOFF, limit=10) == 0


def test_purges_old_audit_events(session, tenant):
    def event(days_ago):
        e = AuditEvent(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            actor_name="a@b.c",
            action="pipeline.create",
            target_type="pipeline",
            created_at=NOW - timedelta(days=days_ago),
        )
        session.add(e)
        return e.id

    event(400)
    kept = event(10)
    session.commit()

    assert purge_audit(session, NOW - timedelta(days=365)) == 1
    assert set(session.scalars(sa.select(AuditEvent.id))) == {kept}


def test_purges_old_sent_alerts_and_keeps_pending_ones(session, tenant):
    from ferryman.db.models.alert import AlertDelivery
    from ferryman.retention import purge_deliveries

    def delivery(days_ago, status):
        d = AlertDelivery(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            channel_name="ops",
            event="run_failed",
            payload={"text": "t"},
            status=status,
            attempts=1,
            next_attempt_at=NOW,
            created_at=NOW - timedelta(days=days_ago),
        )
        session.add(d)
        return d.id

    delivery(200, "sent")
    delivery(200, "failed")
    owed = delivery(200, "pending")
    recent = delivery(10, "sent")
    session.commit()

    assert purge_deliveries(session, CUTOFF) == 2
    assert set(session.scalars(sa.select(AlertDelivery.id))) == {owed, recent}


def test_never_purges_a_run_still_holding_its_place_under_a_limit(session, tenant):
    # Canceled while a worker held it, and that worker has not let go: its row is what keeps
    # another run off its connections (Copilot's review of #480).
    from datetime import datetime, timezone

    p = _pipeline(session, tenant)
    stopping = _run(session, p, 200, RunStatus.CANCELED)
    run_out = _run(session, p, 199, RunStatus.CANCELED)
    _run(session, p, 1)
    now = datetime.now(timezone.utc)
    session.get(PipelineRun, stopping).releasing_until = now + timedelta(minutes=5)
    session.get(PipelineRun, run_out).releasing_until = now - timedelta(seconds=1)
    session.commit()

    purge_runs(session, CUTOFF)

    left = _left(session, p)
    assert stopping in left
    assert run_out not in left


def _job(session, tenant, name="j"):
    job = Job(id=uuid.uuid4(), tenant_id=tenant.id, name=name, schedule_type=ScheduleType.MANUAL)
    session.add(job)
    session.flush()
    return job


def _job_run(session, job, days_ago, status=JobRunStatus.SUCCEEDED):
    run = JobRun(
        id=uuid.uuid4(),
        tenant_id=job.tenant_id,
        job_id=job.id,
        status=status,
        steps=[],
        queued_at=NOW - timedelta(days=days_ago),
    )
    session.add(run)
    session.flush()
    return run.id


def _job_runs_left(session, job):
    return set(session.scalars(sa.select(JobRun.id).where(JobRun.job_id == job.id)))


def test_purges_a_job_s_old_runs_with_their_sql_attempts(session, tenant):
    job = _job(session, tenant)
    old = _job_run(session, job, 120)
    recent = _job_run(session, job, 10)
    session.add(
        SqlStepRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            job_run_id=old,
            position=0,
            connection_id=uuid.uuid4(),
            status=RunStatus.SUCCEEDED,
        )
    )
    session.commit()

    assert purge_job_runs(session, CUTOFF) == 1
    assert _job_runs_left(session, job) == {recent}
    assert session.scalars(sa.select(SqlStepRun.id)).all() == []


def test_keeps_a_job_s_latest_run_however_old(session, tenant):
    job = _job(session, tenant)
    older = _job_run(session, job, 200)
    latest = _job_run(session, job, 120)
    session.commit()

    assert purge_job_runs(session, CUTOFF) == 1
    assert older not in _job_runs_left(session, job)
    assert _job_runs_left(session, job) == {latest}


def test_never_purges_a_job_run_still_going(session, tenant):
    job = _job(session, tenant)
    going = _job_run(session, job, 200, status=JobRunStatus.RUNNING)
    latest = _job_run(session, job, 1)
    session.commit()

    assert purge_job_runs(session, CUTOFF) == 0
    assert _job_runs_left(session, job) == {going, latest}


def test_a_job_run_waits_for_the_pipeline_runs_that_were_its_steps(session, tenant):
    job = _job(session, tenant)
    old = _job_run(session, job, 120)
    latest = _job_run(session, job, 1)
    pipeline = _pipeline(session, tenant)
    step = _run(session, pipeline, 120)
    session.execute(sa.update(PipelineRun).where(PipelineRun.id == step).values(job_run_id=old))
    session.commit()

    assert purge_job_runs(session, CUTOFF) == 0

    session.execute(sa.delete(PipelineRun).where(PipelineRun.id == step))
    session.commit()
    assert purge_job_runs(session, CUTOFF) == 1
    assert _job_runs_left(session, job) == {latest}


def test_a_running_job_runs_steps_are_kept_however_old(session, tenant):
    # A step's attempt is what its job run reads each tick: a group can wait on a paused
    # pipeline past the cutoff, and the step whose attempt went would be queued again.
    job = _job(session, tenant)
    going = _job_run(session, job, 120, JobRunStatus.RUNNING)
    pipeline = _pipeline(session, tenant)
    step = _run(session, pipeline, 120)
    _run(session, pipeline, 1)
    session.execute(sa.update(PipelineRun).where(PipelineRun.id == step).values(job_run_id=going))
    session.commit()

    assert purge_runs(session, CUTOFF) == 0

    session.get(JobRun, going).status = JobRunStatus.SUCCEEDED
    session.commit()
    assert purge_runs(session, CUTOFF) == 1
