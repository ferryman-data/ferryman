import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa

from ferryman import jobs
from ferryman.db.models.alert import AlertChannel, AlertDelivery
from ferryman.db.models.job import Job, JobRun, JobStep, SqlStepRun
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.models.secret import Secret
from ferryman.enums import (
    CancelCause,
    ConnectionStatus,
    DeleteStrategy,
    JobRunStatus,
    JobStatus,
    JobStepKind,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    WriteMode,
)
from ferryman.scheduler.service import SchedulerService


def make_pipeline(session, tenant, source_config, dest_config, name, max_retries=0) -> Pipeline:
    p = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=name,
        source_config_id=source_config.id,
        destination_config_id=dest_config.id,
        stream=name,
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
        max_retries=max_retries,
        retry_delay_seconds=60,
    )
    session.add(p)
    session.commit()
    return p


def make_job(
    session, tenant, steps, name="nightly", schedule_type=ScheduleType.MANUAL, schedule_config=None, beside=()
) -> Job:
    # `beside`: the positions of the steps that run beside the step before them.
    job = Job(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=name,
        schedule_type=schedule_type,
        schedule_config=schedule_config,
        status=JobStatus.ACTIVE,
    )
    session.add(job)
    session.flush()
    for position, step in enumerate(steps):
        more = {"job_id": job.id, "position": position, "with_previous": position in beside}
        if isinstance(step, Pipeline):
            session.add(JobStep(kind=JobStepKind.PIPELINE, pipeline_id=step.id, **more))
        else:
            session.add(JobStep(kind=JobStepKind.SQL, **step, **more))
    session.commit()
    return job


def sql_step(dest_config, name="build report", statement="REFRESH MATERIALIZED VIEW report", **more) -> dict:
    return {"name": name, "connection_id": dest_config.id, "statement": statement, **more}


def start(session, job) -> JobRun:
    run_id = jobs.queue_run(session, job)
    session.commit()
    return session.get(JobRun, run_id)


def advance(session, run) -> JobRun:
    jobs.advance(session, run.id)
    session.commit()
    session.refresh(run)
    return run


def runs_of(session, pipeline) -> list[PipelineRun]:
    return list(
        session.scalars(
            sa.select(PipelineRun).where(PipelineRun.pipeline_id == pipeline.id).order_by(PipelineRun.attempt)
        )
    )


def end(session, run, status, error=None, at=None) -> None:
    run.status = status
    run.completed_at = at or datetime.now(timezone.utc)
    run.error_message = error
    session.commit()


@pytest.fixture
def two(session, tenant, source_config, dest_config):
    return [make_pipeline(session, tenant, source_config, dest_config, name) for name in ("orders", "customers")]


@pytest.fixture
def channel(session, tenant):
    secret = Secret(tenant_id=tenant.id, name="alert:ops", ciphertext=b"x")
    session.add(secret)
    session.flush()
    session.add(
        AlertChannel(
            tenant_id=tenant.id, name="ops", url_secret_id=secret.id, url_host="hooks.example.com", format="json"
        )
    )
    session.commit()


def events(session) -> list[str]:
    return list(session.scalars(sa.select(AlertDelivery.event).order_by(AlertDelivery.created_at)))


def test_steps_run_one_after_another_in_order(session, tenant, two):
    orders, customers = two
    run = advance(session, start(session, make_job(session, tenant, two)))

    first = runs_of(session, orders)
    assert [(r.status, r.job_run_id, r.scheduled_for) for r in first] == [(RunStatus.QUEUED, run.id, None)]
    assert runs_of(session, customers) == []

    # Still going: nothing new is queued, however often the job run is looked at.
    advance(session, run)
    assert len(runs_of(session, orders)) == 1 and runs_of(session, customers) == []

    end(session, first[0], RunStatus.SUCCEEDED)
    advance(session, run)
    assert (run.status, run.position) == (JobRunStatus.RUNNING, 1)
    second = runs_of(session, customers)
    assert [r.status for r in second] == [RunStatus.QUEUED]

    end(session, second[0], RunStatus.SUCCEEDED)
    advance(session, run)
    assert (run.status, run.position) == (JobRunStatus.SUCCEEDED, 2)
    assert run.completed_at is not None and run.error_message is None


def test_a_run_keeps_the_steps_it_was_queued_with(session, tenant, two):
    orders, customers = two
    job = make_job(session, tenant, [orders])
    run = start(session, job)
    session.add(JobStep(job_id=job.id, position=1, kind=JobStepKind.PIPELINE, pipeline_id=customers.id))
    session.commit()

    advance(session, run)
    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)
    advance(session, run)

    assert run.status == JobRunStatus.SUCCEEDED
    assert run.steps == [
        {"kind": "PIPELINE", "pipeline_id": str(orders.id), "pipeline_name": "orders", "with_previous": False}
    ]
    assert runs_of(session, customers) == []


def test_a_job_has_one_run_at_a_time(session, tenant, two):
    job = make_job(session, tenant, two)
    start(session, job)
    assert jobs.queue_run(session, job) is None


def test_a_failed_step_is_retried_by_its_job_run_with_the_pipelines_backoff(
    session, tenant, source_config, dest_config
):
    orders = make_pipeline(session, tenant, source_config, dest_config, "orders", max_retries=1)
    run = advance(session, start(session, make_job(session, tenant, [orders])))
    failed_at = datetime.now(timezone.utc)
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom", failed_at)

    # The scheduler's own retry pass leaves a job's step alone.
    SchedulerService(session=session)._enqueue_due_runs()
    assert len(runs_of(session, orders)) == 1

    advance(session, run)
    retry = runs_of(session, orders)[1]
    assert (retry.status, retry.attempt, retry.job_run_id) == (RunStatus.QUEUED, 2, run.id)
    assert retry.scheduled_for.replace(tzinfo=timezone.utc) == failed_at + timedelta(seconds=60)
    assert run.status == JobRunStatus.RUNNING

    end(session, retry, RunStatus.SUCCEEDED)
    assert advance(session, run).status == JobRunStatus.SUCCEEDED


def test_a_pipeline_taken_out_of_its_job_waits_for_the_job_run_that_still_owes_its_step(
    session, tenant, source_config, dest_config
):
    # Its own schedule's run took the place of the retry the job run owed.
    orders = make_pipeline(session, tenant, source_config, dest_config, "orders", max_retries=1)
    run = advance(session, start(session, make_job(session, tenant, [orders])))
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")
    session.execute(sa.delete(JobStep))
    orders.schedule_type, orders.schedule_config = ScheduleType.FIXED_INTERVAL, {"interval_seconds": 0}
    session.commit()

    SchedulerService(session=session)._enqueue_due_runs()
    assert len(runs_of(session, orders)) == 1

    advance(session, run)
    end(session, runs_of(session, orders)[1], RunStatus.SUCCEEDED)
    assert advance(session, run).status == JobRunStatus.SUCCEEDED
    SchedulerService(session=session)._enqueue_due_runs()
    assert [r.job_run_id for r in runs_of(session, orders)].count(None) == 1


def test_a_paused_pipeline_taken_out_of_its_job_before_its_first_attempt_waits_for_the_job_run_too(
    session, tenant, source_config, dest_config
):
    # Its step was held while it was paused, so no run of it was the job's: its schedule ran it,
    # and the job run then queued its own first attempt as well.
    orders = make_pipeline(session, tenant, source_config, dest_config, "orders")
    orders.status = PipelineStatus.PAUSED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, [orders])))
    assert runs_of(session, orders) == [] and run.status == JobRunStatus.RUNNING
    session.execute(sa.delete(JobStep))
    orders.schedule_type, orders.schedule_config = ScheduleType.FIXED_INTERVAL, {"interval_seconds": 0}
    orders.status = PipelineStatus.ACTIVE
    session.commit()

    SchedulerService(session=session)._enqueue_due_runs()
    assert runs_of(session, orders) == []

    advance(session, run)
    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)
    assert advance(session, run).status == JobRunStatus.SUCCEEDED
    SchedulerService(session=session)._enqueue_due_runs()
    assert [r.job_run_id for r in runs_of(session, orders)].count(None) == 1


def test_a_step_out_of_retries_fails_the_job_and_later_steps_never_run(session, tenant, two, channel):
    orders, customers = two
    run = advance(session, start(session, make_job(session, tenant, two)))
    only = runs_of(session, orders)[0]
    only.status = RunStatus.FAILED
    only.completed_at = datetime.now(timezone.utc)
    only.error_message = "Traceback (most recent call last):\n  File x\nValueError: boom"
    session.commit()
    # The pipeline's own failure alert is the job's to send.
    from ferryman.alerts import record_run_finished

    record_run_finished(session, only.id)
    session.commit()
    assert events(session) == []

    advance(session, run)

    assert run.status == JobRunStatus.FAILED
    assert run.error_message == "Step 1 (orders) failed after 1 attempt: ValueError: boom"
    assert runs_of(session, customers) == []
    assert events(session) == ["job_failed"]
    payload = session.scalar(sa.select(AlertDelivery.payload))
    assert payload["job"]["name"] == "nightly" and payload["job_run"]["step"] == 1
    assert payload["text"] == "Ferryman: job nightly failed. Step 1 (orders) failed after 1 attempt: ValueError: boom"


def test_a_job_alerts_once_per_incident_and_once_when_it_recovers(session, tenant, two, channel):
    orders, _ = two
    job = make_job(session, tenant, [orders])
    for _ in range(2):
        run = advance(session, start(session, job))
        end(session, runs_of(session, orders)[-1], RunStatus.CONFIG_ERROR, "bad key")
        assert advance(session, run).status == JobRunStatus.FAILED
    assert events(session) == ["job_failed"]

    for _ in range(2):
        run = advance(session, start(session, job))
        end(session, [r for r in runs_of(session, orders) if r.status == RunStatus.QUEUED][0], RunStatus.SUCCEEDED)
        assert advance(session, run).status == JobRunStatus.SUCCEEDED
    assert events(session) == ["job_failed", "job_recovered"]


def test_a_step_whose_pipeline_is_disabled_fails_the_job(session, tenant, two):
    orders, _ = two
    orders.status = PipelineStatus.DISABLED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, two)))
    assert run.status == JobRunStatus.FAILED
    assert run.error_message == "Step 1 (orders): the pipeline is disabled."
    assert runs_of(session, orders) == []


def test_a_step_disabled_while_it_was_queued_fails_the_job_and_alerts(session, tenant, two, channel):
    # Its worker cancels the queued run: the job run ended canceled, which no alert says.
    from ferryman.worker.executor import RunExecutor
    from tests.worker.conftest import fake_registry

    orders, _ = two
    run = advance(session, start(session, make_job(session, tenant, two)))
    (queued,) = runs_of(session, orders)
    orders.status = PipelineStatus.DISABLED
    queued.status, queued.claim_token = RunStatus.CLAIMED, uuid.uuid4()
    session.commit()
    RunExecutor(session=session, registry=fake_registry(None), worker_id="w").execute(queued.id)
    session.refresh(queued)
    assert (queued.status, queued.cancel_cause) == (RunStatus.CANCELED, CancelCause.DISABLE)

    run = advance(session, run)
    assert run.status == JobRunStatus.FAILED
    assert run.error_message == "Step 1 (orders): the pipeline was disabled."
    assert events(session) == ["job_failed"]


def test_a_step_whose_pipeline_is_paused_waits_until_it_is_resumed(session, tenant, two, channel):
    orders, customers = two
    orders.status = PipelineStatus.PAUSED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, two)))
    assert (run.status, run.position) == (JobRunStatus.RUNNING, 0)
    assert runs_of(session, orders) == []
    assert events(session) == []

    orders.status = PipelineStatus.ACTIVE
    session.commit()
    advance(session, run)
    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)
    assert advance(session, run).position == 1
    assert len(runs_of(session, customers)) == 1


@pytest.mark.parametrize("cause", [CancelCause.EDIT, CancelCause.RESTART, CancelCause.MOVE])
def test_a_retry_an_edit_canceled_is_queued_again_at_once(session, tenant, source_config, dest_config, cause):
    orders = make_pipeline(session, tenant, source_config, dest_config, "orders", max_retries=1)
    run = advance(session, start(session, make_job(session, tenant, [orders])))
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")
    advance(session, run)
    retry = runs_of(session, orders)[1]
    retry.cancel_cause = cause
    end(session, retry, RunStatus.CANCELED, "Canceled: the pipeline's behavior was changed")

    assert advance(session, run).status == JobRunStatus.RUNNING
    again = [r for r in runs_of(session, orders) if r.status == RunStatus.QUEUED]
    assert [(r.attempt, r.scheduled_for, r.job_run_id) for r in again] == [(2, None, run.id)]

    end(session, again[0], RunStatus.SUCCEEDED)
    assert advance(session, run).status == JobRunStatus.SUCCEEDED


def test_a_retry_a_pause_canceled_is_held_and_queued_again_once_resumed(session, tenant, source_config, dest_config):
    orders = make_pipeline(session, tenant, source_config, dest_config, "orders", max_retries=1)
    run = advance(session, start(session, make_job(session, tenant, [orders])))
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")
    advance(session, run)
    retry = runs_of(session, orders)[1]
    retry.cancel_cause = CancelCause.PAUSE
    end(session, retry, RunStatus.CANCELED, "Canceled: the pipeline was paused")
    orders.status = PipelineStatus.PAUSED
    session.commit()

    for _ in range(2):
        assert advance(session, run).status == JobRunStatus.RUNNING
    assert [r.status for r in runs_of(session, orders)] == [RunStatus.FAILED, RunStatus.CANCELED]

    orders.status = PipelineStatus.ACTIVE
    session.commit()
    advance(session, run)
    assert [r.attempt for r in runs_of(session, orders) if r.status == RunStatus.QUEUED] == [2]


def test_a_failed_step_out_of_retries_fails_the_job_though_its_pipeline_is_paused(
    session, tenant, source_config, dest_config
):
    orders = make_pipeline(session, tenant, source_config, dest_config, "orders")
    run = advance(session, start(session, make_job(session, tenant, [orders])))
    orders.status = PipelineStatus.PAUSED
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")
    assert advance(session, run).status == JobRunStatus.FAILED


def test_a_step_waits_for_a_run_of_its_pipeline_that_is_already_going(session, tenant, two):
    orders, _ = two
    own = PipelineRun(tenant_id=tenant.id, pipeline_id=orders.id, status=RunStatus.RUNNING)
    session.add(own)
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, two)))
    assert run.status == JobRunStatus.RUNNING and len(runs_of(session, orders)) == 1

    end(session, own, RunStatus.SUCCEEDED)
    advance(session, run)
    # That run was not the job's: the step still runs the pipeline itself.
    assert [r.job_run_id for r in runs_of(session, orders)] == [None, run.id]
    assert run.position == 0


def test_a_step_waits_while_a_connection_holds_its_pipeline(session, tenant, two, dest_config):
    orders, _ = two
    dest_config.status = ConnectionStatus.PAUSED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, two)))
    assert run.status == JobRunStatus.RUNNING and runs_of(session, orders) == []

    dest_config.status = ConnectionStatus.ACTIVE
    session.commit()
    advance(session, run)
    assert len(runs_of(session, orders)) == 1


def test_canceling_a_steps_run_cancels_the_job_run(session, tenant, two):
    orders, customers = two
    run = advance(session, start(session, make_job(session, tenant, two)))
    end(session, runs_of(session, orders)[0], RunStatus.CANCELED)
    advance(session, run)
    assert (run.status, run.error_message) == (JobRunStatus.CANCELED, "Step 1 (orders): its run was canceled.")
    assert runs_of(session, customers) == []


def sql_runs(session, run) -> list[SqlStepRun]:
    return list(
        session.scalars(
            sa.select(SqlStepRun)
            .where(SqlStepRun.job_run_id == run.id)
            .order_by(SqlStepRun.position, SqlStepRun.attempt)
        )
    )


def test_a_sql_step_is_queued_for_a_worker_after_the_steps_before_it(session, tenant, two, dest_config):
    orders, _ = two
    run = advance(session, start(session, make_job(session, tenant, [orders, sql_step(dest_config)])))
    assert sql_runs(session, run) == []
    assert run.steps[1] == {
        "kind": "SQL",
        "name": "build report",
        "connection_id": str(dest_config.id),
        "connection_name": "Test Dest",
        "statement": "REFRESH MATERIALIZED VIEW report",
        "max_retries": 0,
        "retry_delay_seconds": 60,
        "with_previous": False,
    }

    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)
    advance(session, run)
    [queued] = sql_runs(session, run)
    assert (queued.status, queued.position, queued.attempt, queued.connection_id) == (
        RunStatus.QUEUED,
        1,
        1,
        dest_config.id,
    )

    end(session, queued, RunStatus.SUCCEEDED)
    assert advance(session, run).status == JobRunStatus.SUCCEEDED


def test_a_job_run_whose_waiting_retry_was_canceled_says_what_canceled_it(session, tenant, source_config, dest_config):
    orders = make_pipeline(session, tenant, source_config, dest_config, "orders", max_retries=1)
    run = advance(session, start(session, make_job(session, tenant, [orders])))
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")
    advance(session, run)
    end(session, runs_of(session, orders)[1], RunStatus.CANCELED, "Canceled: the pipeline was paused")
    advance(session, run)
    assert (run.status, run.error_message) == (
        JobRunStatus.CANCELED,
        "Step 1 (orders): its retry was canceled: the pipeline was paused.",
    )


def test_a_job_run_whose_step_a_person_canceled_names_nobody(session, tenant, two):
    run = advance(session, start(session, make_job(session, tenant, two)))
    end(session, runs_of(session, two[0])[0], RunStatus.CANCELED, "Canceled by ada@example.com")
    advance(session, run)
    assert run.error_message == "Step 1 (orders): its run was canceled."


def test_a_failed_sql_step_is_not_retried_unless_it_was_given_retries(session, tenant, dest_config, channel):
    run = advance(session, start(session, make_job(session, tenant, [sql_step(dest_config)])))
    end(session, sql_runs(session, run)[0], RunStatus.FAILED, 'duplicate key value (id)=(42) violates "report_pkey"')
    advance(session, run)

    assert run.status == JobRunStatus.FAILED and len(sql_runs(session, run)) == 1
    # The database's words can quote a row: they stay on the attempt, off the job run and the alert.
    assert "(id)=(42)" in sql_runs(session, run)[0].error_message
    assert "(id)=(42)" not in run.error_message
    text = session.scalar(sa.select(AlertDelivery.payload))["text"]
    assert text == "Ferryman: job nightly failed. Step 1 (build report) failed. Its error is on the job run's page."


def test_a_sql_step_given_retries_is_retried_with_backoff_and_then_fails(session, tenant, dest_config):
    step = sql_step(dest_config, max_retries=1, retry_delay_seconds=30)
    run = advance(session, start(session, make_job(session, tenant, [step])))
    failed_at = datetime.now(timezone.utc)
    end(session, sql_runs(session, run)[0], RunStatus.FAILED, "deadlock", failed_at)

    advance(session, run)
    retry = sql_runs(session, run)[1]
    assert (retry.status, retry.attempt) == (RunStatus.QUEUED, 2)
    assert retry.scheduled_for.replace(tzinfo=timezone.utc) == failed_at + timedelta(seconds=30)

    end(session, retry, RunStatus.FAILED, "deadlock")
    advance(session, run)
    assert run.status == JobRunStatus.FAILED
    assert run.error_message == "Step 1 (build report) failed after 2 attempts. Its error is on the step."


def test_a_sql_step_stopped_on_an_error_a_retry_would_repeat_is_never_retried(session, tenant, dest_config):
    step = sql_step(dest_config, max_retries=3)
    run = advance(session, start(session, make_job(session, tenant, [step])))
    end(session, sql_runs(session, run)[0], RunStatus.CONFIG_ERROR, 'relation "report" does not exist')
    advance(session, run)
    assert run.status == JobRunStatus.FAILED and len(sql_runs(session, run)) == 1


def test_canceling_a_job_run_cancels_the_step_that_is_running(session, tenant, two, channel):
    orders, customers = two
    run = advance(session, start(session, make_job(session, tenant, two)))
    going = runs_of(session, orders)[0]
    going.status = RunStatus.RUNNING
    going.claim_token = uuid.uuid4()
    session.add(RunClaim(run_id=going.id, worker_id="w"))
    session.commit()

    assert jobs.cancel_run(session, run.id, "Canceled by Ada", hold_seconds=600) is True
    session.commit()
    session.refresh(run)
    session.refresh(going)

    assert (run.status, run.error_message) == (JobRunStatus.CANCELED, "Canceled by Ada")
    assert (going.status, going.claim_token, going.error_message) == (RunStatus.CANCELED, None, "Canceled by Ada")
    # Its worker has yet to let go: the run keeps its place under its connections' limits.
    assert going.releasing_until is not None
    assert session.scalar(sa.select(sa.func.count()).select_from(RunClaim)) == 0
    assert events(session) == []

    advance(session, run)
    assert runs_of(session, customers) == []
    assert jobs.cancel_run(session, run.id, "again", hold_seconds=600) is False


def test_canceling_a_job_run_cancels_its_queued_sql_step(session, tenant, dest_config):
    run = advance(session, start(session, make_job(session, tenant, [sql_step(dest_config)])))
    jobs.cancel_run(session, run.id, "Canceled by Ada", hold_seconds=None)
    session.commit()
    [step_run] = sql_runs(session, run)
    session.refresh(step_run)
    assert (step_run.status, step_run.claim_token) == (RunStatus.CANCELED, None)


def test_canceling_while_a_retry_was_still_to_be_queued_leaves_nothing_to_retry(
    session, tenant, source_config, dest_config
):
    orders = make_pipeline(session, tenant, source_config, dest_config, "orders", max_retries=2)
    run = advance(session, start(session, make_job(session, tenant, [orders])))
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")

    jobs.cancel_run(session, run.id, "Canceled by Ada", hold_seconds=600)
    session.commit()

    failed, marker = runs_of(session, orders)
    assert (marker.status, marker.attempt, marker.job_run_id) == (RunStatus.CANCELED, 2, run.id)
    assert marker.completed_at is not None and marker.error_message == "Canceled by Ada"
    # Neither the scheduler nor a later look at the job run queues that retry.
    SchedulerService(session=session).tick()
    assert len(runs_of(session, orders)) == 2


def test_a_scheduled_job_is_queued_when_due_and_once_per_slot(session, tenant, two):
    job = make_job(
        session, tenant, two, schedule_type=ScheduleType.FIXED_INTERVAL, schedule_config={"interval_seconds": 3600}
    )
    manual = make_job(session, tenant, [], name="by hand")
    paused = make_job(session, tenant, [], name="paused", schedule_type=ScheduleType.FIXED_INTERVAL)
    paused.status = JobStatus.PAUSED
    session.commit()

    assert jobs.enqueue_due(session) == 1
    assert jobs.enqueue_due(session) == 0
    [run] = session.scalars(sa.select(JobRun)).all()
    assert (run.job_id, run.status) == (job.id, JobRunStatus.RUNNING)
    assert run.scheduled_for.replace(tzinfo=timezone.utc) == job.created_at.replace(tzinfo=timezone.utc)
    assert jobs.latest_run(session, manual.id) is None and jobs.latest_run(session, paused.id) is None

    # Finished: the next slot is an interval after it ended, not yet due.
    run.status = JobRunStatus.SUCCEEDED
    run.completed_at = datetime.now(timezone.utc)
    session.commit()
    assert jobs.enqueue_due(session) == 0
    assert jobs.next_run_at(job, run) == run.completed_at.replace(tzinfo=timezone.utc) + timedelta(hours=1)


def test_the_schedulers_tick_starts_a_due_job_and_its_first_step(session, tenant, two):
    orders, _ = two
    make_job(
        session, tenant, two, schedule_type=ScheduleType.FIXED_INTERVAL, schedule_config={"interval_seconds": 3600}
    )
    SchedulerService(session=session).tick()
    assert [r.status for r in runs_of(session, orders)] == [RunStatus.QUEUED]


def test_one_job_run_that_cannot_be_advanced_does_not_stop_the_others(session, tenant, two):
    orders, customers = two
    broken = start(session, make_job(session, tenant, [orders], name="broken"))
    broken.steps = [{"kind": "PIPELINE", "pipeline_id": "not-a-uuid", "pipeline_name": "x"}]
    session.commit()
    fine = start(session, make_job(session, tenant, [customers], name="fine"))

    from unittest.mock import patch

    with patch("ferryman.jobs.log"):
        jobs.advance_running(session)

    assert len(runs_of(session, customers)) == 1
    session.refresh(fine)
    assert fine.status == JobRunStatus.RUNNING


def test_a_sql_step_whose_worker_went_silent_fails(session, tenant, dest_config):
    run = advance(session, start(session, make_job(session, tenant, [sql_step(dest_config)])))
    [step_run] = sql_runs(session, run)
    now = datetime.now(timezone.utc)
    step_run.status = RunStatus.RUNNING
    step_run.claim_token = uuid.uuid4()
    step_run.heartbeat_at = now - timedelta(seconds=700)
    session.commit()

    assert jobs.fail_stale_sql_runs(session, now - timedelta(seconds=900)) == 0
    assert jobs.fail_stale_sql_runs(session, now - timedelta(seconds=600)) == 1
    session.commit()
    session.refresh(step_run)
    assert (step_run.status, step_run.claim_token) == (RunStatus.FAILED, None)
    assert "Whether its SQL finished is not known" in step_run.error_message
    assert advance(session, run).status == JobRunStatus.FAILED


def test_a_step_whose_pipeline_is_gone_fails_the_job(session, tenant, two):
    run = start(session, make_job(session, tenant, two))
    run.steps = [{"kind": "PIPELINE", "pipeline_id": str(uuid.uuid4()), "pipeline_name": "gone"}]
    session.commit()
    assert advance(session, run).error_message == "Step 1 (gone): the pipeline no longer exists."


@pytest.fixture
def three(session, tenant, source_config, dest_config, two):
    return [*two, make_pipeline(session, tenant, source_config, dest_config, "invoices")]


def test_steps_marked_to_run_beside_the_one_before_start_together(session, tenant, three, dest_config):
    orders, customers, invoices = three
    job = make_job(session, tenant, [orders, customers, sql_step(dest_config), invoices], beside={1, 2})
    run = advance(session, start(session, job))

    assert [step["with_previous"] for step in run.steps] == [False, True, True, False]
    assert [r.status for r in runs_of(session, orders) + runs_of(session, customers)] == [RunStatus.QUEUED] * 2
    assert [(r.position, r.status) for r in sql_runs(session, run)] == [(2, RunStatus.QUEUED)]
    assert runs_of(session, invoices) == []

    # The group is done when every one of its steps is: until then the next step waits.
    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)
    end(session, sql_runs(session, run)[0], RunStatus.SUCCEEDED)
    advance(session, run)
    assert (run.status, run.position) == (JobRunStatus.RUNNING, 0)
    assert runs_of(session, invoices) == []

    end(session, runs_of(session, customers)[0], RunStatus.SUCCEEDED)
    advance(session, run)
    assert run.position == 3 and len(runs_of(session, invoices)) == 1

    end(session, runs_of(session, invoices)[0], RunStatus.SUCCEEDED)
    assert advance(session, run).status == JobRunStatus.SUCCEEDED


def test_a_step_marked_first_in_the_table_still_runs_alone(session, tenant, two):
    orders, customers = two
    run = advance(session, start(session, make_job(session, tenant, two, beside={0})))
    assert [step["with_previous"] for step in run.steps] == [False, False]
    assert len(runs_of(session, orders)) == 1 and runs_of(session, customers) == []


def test_a_failed_step_waits_for_the_steps_beside_it_before_the_job_fails(session, tenant, three, channel):
    orders, customers, invoices = three
    run = advance(session, start(session, make_job(session, tenant, three, beside={1})))
    end(session, runs_of(session, customers)[0], RunStatus.FAILED, "boom")

    advance(session, run)
    assert run.status == JobRunStatus.RUNNING and events(session) == []

    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)
    advance(session, run)
    assert (run.status, run.position) == (JobRunStatus.FAILED, 0)
    assert run.error_message == "Step 2 (customers) failed after 1 attempt: boom"
    assert runs_of(session, invoices) == []
    assert session.scalar(sa.select(AlertDelivery.payload))["job_run"]["step"] == 2


def test_a_job_run_says_each_step_of_a_group_that_failed(session, tenant, two, dest_config, channel):
    orders, customers = two
    job = make_job(session, tenant, [orders, customers, sql_step(dest_config)], beside={1, 2})
    run = advance(session, start(session, job))
    end(session, runs_of(session, orders)[0], RunStatus.CANCELED)
    end(session, runs_of(session, customers)[0], RunStatus.FAILED, "boom")
    end(session, sql_runs(session, run)[0], RunStatus.FAILED, "(id)=(42) is a duplicate")
    advance(session, run)

    assert run.status == JobRunStatus.FAILED
    assert run.error_message == (
        "Step 1 (orders): its run was canceled. Step 2 (customers) failed after 1 attempt: boom "
        "Step 3 (build report) failed after 1 attempt. Its error is on the step."
    )
    text = session.scalar(sa.select(AlertDelivery.payload))["text"]
    assert text == (
        "Ferryman: job nightly failed. Step 2 (customers) failed after 1 attempt: boom "
        "Step 3 (build report) failed. Its error is on the job run's page."
    )
    assert session.scalar(sa.select(AlertDelivery.payload))["job_run"]["step"] == 2


def test_a_group_whose_only_trouble_is_a_cancel_ends_canceled(session, tenant, two, channel):
    orders, customers = two
    run = advance(session, start(session, make_job(session, tenant, two, beside={1})))
    end(session, runs_of(session, orders)[0], RunStatus.CANCELED)
    end(session, runs_of(session, customers)[0], RunStatus.SUCCEEDED)
    advance(session, run)
    assert (run.status, run.error_message) == (JobRunStatus.CANCELED, "Step 1 (orders): its run was canceled.")
    assert events(session) == []


def test_a_step_of_a_group_is_retried_while_the_others_run(session, tenant, source_config, dest_config):
    orders = make_pipeline(session, tenant, source_config, dest_config, "orders", max_retries=1)
    customers = make_pipeline(session, tenant, source_config, dest_config, "customers")
    run = advance(session, start(session, make_job(session, tenant, [orders, customers], beside={1})))
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")

    advance(session, run)
    assert [(r.status, r.attempt) for r in runs_of(session, orders)] == [(RunStatus.FAILED, 1), (RunStatus.QUEUED, 2)]
    assert len(runs_of(session, customers)) == 1

    end(session, runs_of(session, orders)[1], RunStatus.SUCCEEDED)
    end(session, runs_of(session, customers)[0], RunStatus.SUCCEEDED)
    assert advance(session, run).status == JobRunStatus.SUCCEEDED


def test_canceling_a_job_run_cancels_every_step_of_the_group_it_is_on(session, tenant, three, dest_config):
    orders, customers, invoices = three
    job = make_job(session, tenant, [orders, customers, sql_step(dest_config), invoices], beside={1, 2})
    run = advance(session, start(session, job))
    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)

    assert jobs.cancel_run(session, run.id, "Canceled by Ada", hold_seconds=None) is True
    session.commit()
    session.refresh(run)

    assert run.status == JobRunStatus.CANCELED
    assert runs_of(session, orders)[0].status == RunStatus.SUCCEEDED
    assert runs_of(session, customers)[0].status == RunStatus.CANCELED
    assert sql_runs(session, run)[0].status == RunStatus.CANCELED
    advance(session, run)
    assert runs_of(session, invoices) == []


def test_a_paused_pipeline_beside_other_steps_holds_the_group_until_it_is_resumed(session, tenant, three, channel):
    orders, customers, invoices = three
    customers.status = PipelineStatus.PAUSED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, three, beside={1})))

    assert len(runs_of(session, orders)) == 1 and runs_of(session, customers) == []
    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)
    advance(session, run)
    # Nothing failed and nothing moved on: the step after them waits for both.
    assert (run.status, run.position) == (JobRunStatus.RUNNING, 0)
    assert runs_of(session, invoices) == [] and events(session) == []

    customers.status = PipelineStatus.ACTIVE
    session.commit()
    advance(session, run)
    assert len(runs_of(session, customers)) == 1 and runs_of(session, invoices) == []
    end(session, runs_of(session, customers)[0], RunStatus.SUCCEEDED)
    advance(session, run)
    assert run.position == 2 and len(runs_of(session, invoices)) == 1


def test_a_pipeline_paused_between_attempts_beside_other_steps_holds_the_group(
    session, tenant, source_config, dest_config, channel
):
    orders = make_pipeline(session, tenant, source_config, dest_config, "orders", max_retries=1)
    customers = make_pipeline(session, tenant, source_config, dest_config, "customers")
    run = advance(session, start(session, make_job(session, tenant, [orders, customers], beside={1})))
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")
    end(session, runs_of(session, customers)[0], RunStatus.SUCCEEDED)
    orders.status = PipelineStatus.PAUSED
    session.commit()

    advance(session, run)
    assert run.status == JobRunStatus.RUNNING and len(runs_of(session, orders)) == 1
    assert events(session) == []

    orders.status = PipelineStatus.ACTIVE
    session.commit()
    advance(session, run)
    assert [(r.status, r.attempt) for r in runs_of(session, orders)] == [(RunStatus.FAILED, 1), (RunStatus.QUEUED, 2)]


def test_a_paused_pipeline_out_of_retries_beside_other_steps_fails_the_job(session, tenant, two):
    orders, customers = two
    run = advance(session, start(session, make_job(session, tenant, two, beside={1})))
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")
    end(session, runs_of(session, customers)[0], RunStatus.SUCCEEDED)
    orders.status = PipelineStatus.PAUSED
    session.commit()
    assert advance(session, run).status == JobRunStatus.FAILED


def test_a_failed_step_beside_a_paused_one_fails_the_job_without_waiting_for_a_resume(session, tenant, three, channel):
    orders, customers, invoices = three
    customers.status = PipelineStatus.PAUSED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, three, beside={1})))
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")

    advance(session, run)
    assert (run.status, run.position) == (JobRunStatus.FAILED, 0)
    assert run.error_message == "Step 1 (orders) failed after 1 attempt: boom"
    assert run.waiting_since is None
    assert runs_of(session, customers) == [] and runs_of(session, invoices) == []
    assert session.scalar(sa.select(AlertDelivery.payload))["job_run"]["step"] == 1
    assert run.ended_steps == {"0": "FAILED", "1": "NOT_RUN"}


def test_a_job_run_keeps_how_each_step_beside_the_failed_one_came_out(session, tenant, three, channel):
    orders, customers, invoices = three
    invoices.status = PipelineStatus.DISABLED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, three, beside={1, 2})))
    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)
    end(session, runs_of(session, customers)[0], RunStatus.CANCELED)

    advance(session, run)
    assert run.status == JobRunStatus.FAILED
    assert run.ended_steps == {"0": "SUCCEEDED", "1": "CANCELED", "2": "FAILED"}


def test_a_job_run_keeps_each_step_s_own_last_status_never_the_job_run_s(
    session, tenant, source_config, dest_config, channel
):
    orders = make_pipeline(session, tenant, source_config, dest_config, "orders")
    customers = make_pipeline(session, tenant, source_config, dest_config, "customers", max_retries=1)
    run = advance(session, start(session, make_job(session, tenant, [orders, customers], beside={1})))
    # customers fails once; the pause cancels its queued retry, which the job run then holds.
    end(session, runs_of(session, customers)[0], RunStatus.FAILED, "boom")
    advance(session, run)
    retry = runs_of(session, customers)[1]
    assert retry.status == RunStatus.QUEUED
    customers.status = PipelineStatus.PAUSED
    retry.cancel_cause = CancelCause.PAUSE
    end(session, retry, RunStatus.CANCELED)
    end(session, runs_of(session, orders)[0], RunStatus.CONFIG_ERROR, "no such table")

    advance(session, run)
    assert run.status == JobRunStatus.FAILED
    # As its attempts say while they are kept: Error for one, the canceled retry for the other.
    assert run.ended_steps == {"0": "CONFIG_ERROR", "1": "CANCELED"}


def test_a_job_run_that_succeeds_or_is_canceled_by_a_person_keeps_no_outcomes(session, tenant, two):
    orders, _ = two
    run = advance(session, start(session, make_job(session, tenant, [orders])))
    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)
    assert advance(session, run).ended_steps is None

    again = advance(session, start(session, make_job(session, tenant, [two[1]], name="second")))
    jobs.cancel_run(session, again.id, "Canceled by a person", None)
    session.commit()
    session.refresh(again)
    assert (again.status, again.ended_steps) == (JobRunStatus.CANCELED, None)


def test_a_failed_step_ends_the_attempt_a_connection_holds_beside_it(session, tenant, two, dest_config):
    orders, _ = two
    run = advance(session, start(session, make_job(session, tenant, [orders, sql_step(dest_config)], beside={1})))
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")
    dest_config.status = ConnectionStatus.PAUSED
    session.commit()

    advance(session, run)
    assert run.status == JobRunStatus.FAILED
    held = sql_runs(session, run)[0]
    assert (held.status, held.error_message) == (RunStatus.CANCELED, "Canceled: a step beside it ended the job run")


def test_a_held_attempt_a_worker_claimed_since_the_tick_read_it_is_waited_for(
    session, tenant, two, dest_config, monkeypatch
):
    orders, _ = two
    run = advance(session, start(session, make_job(session, tenant, [orders, sql_step(dest_config)], beside={1})))
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")
    dest_config.status = ConnectionStatus.PAUSED
    session.commit()
    cancel = jobs._cancel_steps

    def claimed_first(session, run, *args, **more):
        # The connection is back and a worker takes the step between the tick's read and its cancel.
        session.execute(sa.update(SqlStepRun).values(status=RunStatus.RUNNING))
        cancel(session, run, *args, **more)

    monkeypatch.setattr(jobs, "_cancel_steps", claimed_first)
    advance(session, run)
    assert run.status == JobRunStatus.RUNNING and run.waiting_since is None
    assert sql_runs(session, run)[0].status == RunStatus.RUNNING

    monkeypatch.undo()
    dest_config.status = ConnectionStatus.ACTIVE
    session.commit()
    end(session, sql_runs(session, run)[0], RunStatus.SUCCEEDED)
    assert advance(session, run).status == JobRunStatus.FAILED


def test_a_failed_step_beside_a_held_one_still_waits_for_a_step_that_is_running(session, tenant, three):
    orders, customers, invoices = three
    customers.status = PipelineStatus.PAUSED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, three, beside={1, 2})))
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")

    advance(session, run)
    assert run.status == JobRunStatus.RUNNING and run.waiting_since is None
    end(session, runs_of(session, invoices)[0], RunStatus.SUCCEEDED)
    assert advance(session, run).status == JobRunStatus.FAILED


def test_a_held_group_is_still_canceled_with_its_job_run(session, tenant, two):
    orders, customers = two
    customers.status = PipelineStatus.PAUSED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, two, beside={1})))
    assert jobs.cancel_run(session, run.id, "Canceled by Ada", hold_seconds=None) is True
    session.commit()
    session.refresh(run)
    assert run.status == JobRunStatus.CANCELED
    assert runs_of(session, orders)[0].status == RunStatus.CANCELED and runs_of(session, customers) == []


def test_a_disabled_pipeline_beside_other_steps_still_fails_the_job_once_they_finish(session, tenant, two):
    orders, customers = two
    customers.status = PipelineStatus.DISABLED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, two, beside={1})))
    assert run.status == JobRunStatus.RUNNING
    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)
    advance(session, run)
    assert (run.status, run.error_message) == (JobRunStatus.FAILED, "Step 2 (customers): the pipeline is disabled.")


def test_a_capped_pipeline_step_is_run_until_it_has_read_to_the_end(session, tenant, two, dest_config):
    orders, _ = two
    job = make_job(session, tenant, [orders, sql_step(dest_config)])
    run = advance(session, start(session, job))
    first = runs_of(session, orders)[0]
    first.checkpoint_data = {"cursor_value": "5", "resume": {"cursor": "5", "key": [5]}}
    end(session, first, RunStatus.SUCCEEDED)

    run = advance(session, run)
    parts = list(
        session.scalars(
            sa.select(PipelineRun).where(PipelineRun.pipeline_id == orders.id).order_by(PipelineRun.queued_at)
        )
    )
    assert [p.status for p in parts] == [RunStatus.SUCCEEDED, RunStatus.QUEUED]
    assert (parts[1].job_run_id, parts[1].attempt, parts[1].scheduled_for) == (run.id, 1, None)
    assert run.position == 0
    assert session.scalars(sa.select(SqlStepRun)).all() == []

    parts[1].checkpoint_data = {"cursor_value": "9"}
    end(session, parts[1], RunStatus.SUCCEEDED)
    run = advance(session, run)
    assert run.position == 1
    assert len(session.scalars(sa.select(SqlStepRun)).all()) == 1


def test_a_capped_step_is_not_over_on_a_part_though_a_restart_is_pending(session, tenant, two, dest_config):
    # The scheduler's own pass leaves such a run to the restart, but a job's step is not done on
    # a part: the SQL after it would run on half a load.
    orders, _ = two
    run = advance(session, start(session, make_job(session, tenant, [orders, sql_step(dest_config)])))
    first = runs_of(session, orders)[0]
    first.checkpoint_data = {"cursor_value": "5", "resume": {"cursor": "5", "key": [5]}}
    end(session, first, RunStatus.SUCCEEDED)
    orders.restart_id = uuid.uuid4()
    session.commit()

    run = advance(session, run)
    assert run.position == 0
    assert session.scalars(sa.select(SqlStepRun)).all() == []
    assert sorted(r.status.value for r in runs_of(session, orders)) == ["QUEUED", "SUCCEEDED"]


def test_a_held_step_beside_one_still_running_is_no_wait_on_a_person(session, tenant, two):
    orders, customers = two
    customers.status = PipelineStatus.PAUSED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, two, beside={1})))
    assert run.waiting_since is None

    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)
    assert advance(session, run).waiting_since is not None


def test_a_wait_at_the_next_group_is_a_wait_of_its_own(session, tenant, two, dest_config, channel):
    # The connection is resumed and the step finishes between two ticks, and the next step is
    # held: it has waited since now, and its alert is still to come.
    orders, customers = two
    run = advance(session, start(session, make_job(session, tenant, two)))
    dest_config.status = ConnectionStatus.PAUSED
    session.commit()
    assert advance(session, run).waiting_since is not None
    long_ago = datetime.now(timezone.utc) - timedelta(hours=2)
    run.waiting_since = run.waiting_alert_at = long_ago
    dest_config.status = ConnectionStatus.ACTIVE
    customers.status = PipelineStatus.PAUSED
    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)

    jobs.advance(session, run.id, 3600)
    session.commit()
    session.refresh(run)
    assert run.position == 1 and run.waiting_alert_at is None
    assert run.waiting_since.replace(tzinfo=timezone.utc) > long_ago + timedelta(hours=1)
    assert events(session) == []


def test_pausing_a_pipeline_cancels_its_queued_step_which_the_job_run_then_holds(session, tenant, two):
    from ferryman.api.queued import cancel_queued

    orders, _ = two
    run = advance(session, start(session, make_job(session, tenant, two)))
    orders.status = PipelineStatus.PAUSED
    cancel_queued(
        session, [orders.id], "Canceled: the pipeline was paused", cause=CancelCause.PAUSE, waiting_only=False
    )
    session.commit()

    run = advance(session, run)
    assert (run.status, run.position) == (JobRunStatus.RUNNING, 0)
    assert run.waiting_since is not None
    assert [r.status for r in runs_of(session, orders)] == [RunStatus.CANCELED]

    orders.status = PipelineStatus.ACTIVE
    session.commit()
    advance(session, run)
    assert sorted(r.status.value for r in runs_of(session, orders)) == ["CANCELED", "QUEUED"]


def test_a_waiting_alert_that_could_not_be_recorded_is_tried_again(session, tenant, two, channel, monkeypatch):
    two[0].status = PipelineStatus.PAUSED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, two)))
    run.waiting_since = datetime.now(timezone.utc) - timedelta(hours=2)
    session.commit()

    def broken(*args, **kwargs):
        raise RuntimeError("no room")

    with monkeypatch.context() as patched:
        patched.setattr(jobs.alerts, "enqueue", broken)
        jobs.advance(session, run.id, 3600)
        session.commit()
    session.refresh(run)
    assert run.waiting_alert_at is None and events(session) == []

    jobs.advance(session, run.id, 3600)
    session.commit()
    assert events(session) == ["job_waiting"]


def test_a_job_run_that_waits_on_a_paused_pipeline_alerts_once_after_the_set_time(session, tenant, two, channel):
    orders, _ = two
    orders.status = PipelineStatus.PAUSED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, two)))
    assert run.waiting_since is not None

    jobs.advance(session, run.id, 3600)
    session.commit()
    assert events(session) == []

    run.waiting_since = datetime.now(timezone.utc) - timedelta(hours=2)
    session.commit()
    for _ in range(2):
        jobs.advance(session, run.id, 3600)
        session.commit()
    assert events(session) == ["job_waiting"]
    sent = session.scalars(sa.select(AlertDelivery)).one()
    assert sent.payload["text"] == (
        "Ferryman: job nightly has waited more than 1h and will not go on by itself. "
        "Step 1 (orders): its pipeline is paused."
    )
    assert sent.payload["job_run"] == {"id": str(run.id), "status": "RUNNING", "step": 1}

    orders.status = PipelineStatus.ACTIVE
    session.commit()
    run = advance(session, run)
    assert (run.waiting_since, run.waiting_alert_at) == (None, None)


def test_a_job_run_never_alerts_of_a_wait_when_the_time_is_zero(session, tenant, two, channel):
    two[0].status = PipelineStatus.PAUSED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, two)))
    run.waiting_since = datetime.now(timezone.utc) - timedelta(days=2)
    session.commit()
    advance(session, run)
    assert events(session) == []


@pytest.mark.parametrize("state", [ConnectionStatus.PAUSED, ConnectionStatus.DISABLED])
def test_a_scheduled_job_a_connection_holds_is_not_queued_until_it_is_back(
    session, tenant, two, source_config, dest_config, state
):
    hourly = {"schedule_type": ScheduleType.FIXED_INTERVAL, "schedule_config": {"interval_seconds": 3600}}
    loads = make_job(session, tenant, two[:1], name="loads", **hourly)
    report = make_job(session, tenant, [sql_step(dest_config)], name="report", **hourly)

    # Either end of a pipeline step holds its job; a SQL step's connection holds its own.
    source_config.status = state
    session.commit()
    assert jobs.enqueue_due(session) == 1
    assert jobs.latest_run(session, loads.id) is None and jobs.latest_run(session, report.id) is not None

    source_config.status = ConnectionStatus.ACTIVE
    dest_config.status = state
    session.commit()
    assert jobs.enqueue_due(session) == 0

    dest_config.status = ConnectionStatus.ACTIVE
    session.commit()
    assert jobs.enqueue_due(session) == 1
    assert jobs.latest_run(session, loads.id) is not None


def test_a_step_a_paused_connection_holds_counts_as_waiting_on_a_person(session, tenant, two, dest_config):
    dest_config.status = ConnectionStatus.PAUSED
    session.commit()
    run = advance(session, start(session, make_job(session, tenant, [sql_step(dest_config)])))
    assert run.waiting_since is not None

    dest_config.status = ConnectionStatus.ACTIVE
    session.commit()
    assert advance(session, run).waiting_since is None

    held = advance(session, start(session, make_job(session, tenant, two, name="loads")))
    assert held.waiting_since is None
    dest_config.status = ConnectionStatus.PAUSED
    session.commit()
    assert advance(session, held).waiting_since is not None


def test_a_job_run_keeps_what_each_finished_step_produced(session, tenant, two, dest_config):
    orders, _ = two
    job = make_job(session, tenant, [orders, sql_step(dest_config), sql_step(dest_config, name="audit")])
    run = advance(session, start(session, job))
    assert run.outputs is None

    # Two parts of a capped read: their rows together, from the first's watermark to the last's.
    first = runs_of(session, orders)[0]
    first.records_extracted, first.records_written, first.records_inserted = 10, 10, 10
    first.read_from = "2026-11-01"
    first.started_at = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)
    first.checkpoint_data = {"cursor_column": "at", "cursor_value": "2026-11-15", "resume": {"cursor": "x", "key": []}}
    end(session, first, RunStatus.SUCCEEDED)
    advance(session, run)
    assert run.outputs is None
    second = [r for r in session.scalars(sa.select(PipelineRun).where(PipelineRun.pipeline_id == orders.id))][-1]
    second.records_extracted, second.records_written, second.records_inserted = 5, 4, 4
    second.read_from = "2026-11-15"
    second.checkpoint_data = {"cursor_column": "at", "cursor_value": "2026-11-30"}
    end(session, second, RunStatus.SUCCEEDED, at=datetime(2026, 11, 30, 6, 5, tzinfo=timezone.utc))
    advance(session, run)

    assert run.outputs == {
        "0": {
            "rows_read": 15,
            "rows_written": 14,
            "rows_inserted": 14,
            # A count one of the runs doesn't know is not a sum of the others.
            "rows_updated": None,
            "rows_deleted": None,
            "started_at": "2026-11-30T06:00:00+00:00",
            "completed_at": "2026-11-30T06:05:00+00:00",
            "watermark_before": "2026-11-01",
            "watermark_after": "2026-11-30",
        }
    }
    # The SQL step after it is queued in the transaction that kept them.
    [queued] = sql_runs(session, run)
    queued.rows_affected = 3
    queued.started_at = datetime(2026, 11, 30, 6, 6, tzinfo=timezone.utc)
    end(session, queued, RunStatus.SUCCEEDED, at=datetime(2026, 11, 30, 6, 7, tzinfo=timezone.utc))
    advance(session, run)
    assert run.outputs["1"] == {
        "rows_affected": 3,
        "started_at": "2026-11-30T06:06:00+00:00",
        "completed_at": "2026-11-30T06:07:00+00:00",
    }


def test_a_job_run_that_fails_keeps_what_the_steps_beside_the_failed_one_produced(session, tenant, two, dest_config):
    orders, customers = two
    job = make_job(session, tenant, [orders, customers, sql_step(dest_config)], beside={1, 2})
    run = advance(session, start(session, job))
    done = runs_of(session, customers)[0]
    done.records_extracted = done.records_written = 4
    end(session, done, RunStatus.SUCCEEDED)
    end(session, runs_of(session, orders)[0], RunStatus.FAILED, "boom")
    # Still going beside them: the run ends once it has, and it produced nothing.
    end(session, sql_runs(session, run)[0], RunStatus.CANCELED)
    advance(session, run)

    assert run.status == JobRunStatus.FAILED
    assert list(run.outputs) == ["1"]
    assert run.outputs["1"]["rows_written"] == 4


def test_a_canceled_job_run_keeps_what_the_finished_steps_of_its_group_produced(session, tenant, two):
    orders, _ = two
    run = advance(session, start(session, make_job(session, tenant, two, beside={1})))
    end(session, runs_of(session, orders)[0], RunStatus.SUCCEEDED)
    assert jobs.cancel_run(session, run.id, "Canceled by Ada", hold_seconds=None) is True
    session.commit()
    session.refresh(run)
    assert list(run.outputs) == ["0"]


def test_a_run_is_queued_with_the_jobs_parameters_at_their_defaults(session, tenant, dest_config):
    job = make_job(session, tenant, [sql_step(dest_config)])
    job.parameters = [
        {"name": "day", "type": "DATE", "default": None},
        {"name": "limit", "type": "INTEGER", "default": "100"},
    ]
    session.commit()
    run = start(session, job)
    assert run.parameters == {
        "day": {"type": "DATE", "value": None},
        "limit": {"type": "INTEGER", "value": "100"},
    }
    # An edit of the job changes the next run, never this one.
    job.parameters = None
    session.commit()
    session.refresh(run)
    assert run.parameters["limit"]["value"] == "100"
