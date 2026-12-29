import logging
import uuid
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import cast

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ferryman import alerts
from ferryman.connection_state import holders, job_is_held, pipeline_is_held
from ferryman.db.models.connection import Connection
from ferryman.db.models.job import Job, JobRun, JobStep, SqlStepRun
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.session import database_now, is_unique_violation, rows_changed
from ferryman.enums import (
    ACTIVE_RUN_STATUSES,
    SQL_STEP_ACTIVE_STATUSES,
    CancelCause,
    ConnectionStatus,
    JobRunStatus,
    JobStatus,
    JobStepKind,
    PipelineStatus,
    RunStatus,
    ScheduleType,
)
from ferryman.latest import latest
from ferryman.parameters import for_run, step_label
from ferryman.run_limits import hold
from ferryman.scheduler.evaluator import PUT_OFF, left_more, next_run_time, retry_after
from ferryman.utc import aware, iso

# A job (#213) is an ordered list of steps. A job run works through the copy of them it was queued
# with, a group at a time: a step alone, or the steps marked to run beside it (group_at). A
# PIPELINE step is a run of that pipeline carrying the job run's id, a SQL step (#431) a
# sql_step_runs row a worker claims. Nothing here runs a step: `advance` reads what became of each
# current step's latest attempt and queues what comes next, under the job run's row lock, so two
# schedulers, or a scheduler and a cancel, never act on one job run at once.

log = logging.getLogger(__name__)


def group_at(steps: list, position: int) -> range:
    # The steps that run side by side from `position`, a group's first step: it and every step
    # after it marked with_previous. A step alone is a group of one.
    end = position + 1
    while end < len(steps) and steps[end].get("with_previous"):
        end += 1
    return range(position, min(end, len(steps)))


def snapshot(session: Session, job_id: uuid.UUID) -> list[dict]:
    # The job's steps as a job run keeps them, names included, so the history reads the same
    # after a rename or a delete.
    rows = session.execute(
        sa.select(JobStep, Pipeline.name, Connection.name)
        .outerjoin(Pipeline, Pipeline.id == JobStep.pipeline_id)
        .outerjoin(Connection, Connection.id == JobStep.connection_id)
        .where(JobStep.job_id == job_id)
        .order_by(JobStep.position)
    ).all()
    steps: list[dict] = []
    for step, pipeline_name, connection_name in rows:
        if step.kind == JobStepKind.PIPELINE:
            copied = {"kind": step.kind.value, "pipeline_id": str(step.pipeline_id), "pipeline_name": pipeline_name}
        else:
            copied = {
                "kind": step.kind.value,
                "name": step.name,
                "connection_id": str(step.connection_id),
                "connection_name": connection_name,
                "statement": step.statement,
                "max_retries": step.max_retries,
                "retry_delay_seconds": step.retry_delay_seconds,
            }
        # Never on the first: a row written around the API can't make a group with no start.
        copied["with_previous"] = bool(step.with_previous) and bool(steps)
        steps.append(copied)
    return steps


def job_of_pipeline(session, pipeline_ids) -> dict:
    # The job each of these pipelines is a step of, for a pipeline's answer and its guards.
    if not pipeline_ids:
        return {}
    rows = session.execute(
        sa.select(JobStep.pipeline_id, Job.id, Job.name)
        .join(Job, Job.id == JobStep.job_id)
        .where(JobStep.pipeline_id.in_(list(pipeline_ids)))
    )
    return {pipeline_id: {"id": str(job_id), "name": name} for pipeline_id, job_id, name in rows}


def sql_steps_on(session, connection_id) -> list[str]:
    # The jobs whose SQL steps run on a connection, by name: it can't be deleted, or stop being a
    # destination, while one does.
    return sorted(
        set(
            session.scalars(
                sa.select(Job.name)
                .join(JobStep, JobStep.job_id == Job.id)
                .where(JobStep.connection_id == connection_id)
            )
        )
    )


def queue_run(
    session: Session,
    job: Job,
    scheduled_for: datetime | None = None,
    *,
    start: int = 0,
    skipped: Collection[int] = (),
    retry_of: uuid.UUID | None = None,
    parameters: dict | None = None,
    outputs: dict | None = None,
) -> uuid.UUID | None:
    # In the caller's transaction, inside a savepoint: None when the job already has a run going,
    # or another scheduler took the slot (the two unique indexes on job_runs decide, never a read).
    # `start` is the first step of the group it begins at, and `skipped` the steps of that group
    # it leaves out: a run a person starts from a step, or a retry of the run `retry_of`.
    # `parameters` are the job's parameters at the values this run has (parameters.for_run), its
    # defaults when none are given; `outputs` what the steps a retry leaves out produced in the
    # run it retries.
    if parameters is None:
        parameters = for_run(job.parameters)
    run_id = uuid.uuid4()
    try:
        with session.begin_nested():
            session.add(
                JobRun(
                    id=run_id,
                    tenant_id=job.tenant_id,
                    job_id=job.id,
                    status=JobRunStatus.RUNNING,
                    steps=snapshot(session, job.id),
                    position=start,
                    start_position=start,
                    skipped=sorted(skipped) or None,
                    retry_of=retry_of,
                    parameters=parameters,
                    outputs=outputs or None,
                    scheduled_for=scheduled_for,
                    queued_at=database_now(session),
                )
            )
            session.flush()
    except IntegrityError as exc:
        if not is_unique_violation(exc):
            raise
        return None
    return run_id


def latest_run(session: Session, job_id: uuid.UUID) -> JobRun | None:
    return session.scalar(latest(JobRun, JobRun.job_id == job_id).execution_options(populate_existing=True))


def next_run_at(job: Job, last: JobRun | None) -> datetime | None:
    # The one rule for when a job's schedule next queues a run, for the scheduler and the API's
    # "next run": a pipeline's own rule (scheduler.evaluator.next_run_time) over the job's runs.
    if job.status != JobStatus.ACTIVE or job.schedule_type == ScheduleType.MANUAL:
        return None
    if last is not None and last.status == JobRunStatus.RUNNING:
        return None
    return next_run_time(
        schedule_type=job.schedule_type,
        schedule_config=job.schedule_config,
        last_run_queued_at=last.queued_at if last else None,
        last_run_completed_at=last.completed_at if last else None,
        last_run_duration_seconds=None,
        first_run_at=job.created_at,
        last_run_scheduled_for=last.scheduled_for if last else None,
        schedule_since=job.schedule_since,
    )


def enqueue_due(session: Session) -> int:
    # The scheduler's pass over jobs with a schedule: one latest-run query per job, each job on
    # its own, committed as it goes. A job a connection holds is left out (connection_state): a pause
    # that commits after this read finds a run that started just before, which waits at the step
    # the connection holds, as a run under way does.
    job_ids = session.scalars(
        sa.select(Job.id).where(
            Job.status == JobStatus.ACTIVE, Job.schedule_type != ScheduleType.MANUAL, ~job_is_held()
        )
    ).all()
    queued = 0
    for job_id in job_ids:
        try:
            job = session.get(Job, job_id, populate_existing=True)
            if job is None:
                continue
            at = next_run_at(job, latest_run(session, job_id))
            if at is not None and at <= datetime.now(timezone.utc) and queue_run(session, job, at) is not None:
                queued += 1
            session.commit()
        except Exception:
            log.exception("Could not schedule job %s", job_id)
            session.rollback()
    return queued


def advance_running(session: Session, waiting_alert_seconds: int = 0) -> None:
    # Ids, not rows: a rollback after one job run's failure expires everything loaded.
    run_ids = session.scalars(sa.select(JobRun.id).where(JobRun.status == JobRunStatus.RUNNING)).all()
    for run_id in run_ids:
        try:
            advance(session, run_id, waiting_alert_seconds)
            session.commit()
        except Exception:
            log.exception("Could not advance job run %s", run_id)
            session.rollback()


def _locked(session: Session, run_id: uuid.UUID, *, wait: bool) -> JobRun | None:
    # The row lock every change to a running job run is made under. (No-op on SQLite, which the
    # control-plane tests use; real on Postgres.)
    return session.scalar(
        sa.select(JobRun)
        .where(JobRun.id == run_id, JobRun.status == JobRunStatus.RUNNING)
        .with_for_update(skip_locked=not wait)
        .execution_options(populate_existing=True)
    )


@dataclass(frozen=True)
class _Ended:
    # How a step ended its job run. `reason` is what leaves Ferryman in the alert: a SQL step
    # gives none, since the database's own message can quote a row's values.
    status: JobRunStatus
    message: str
    reason: str = ""


_WAIT = "wait"
_DONE = "done"
# A step its job run ended without starting: held, beside the step that ended it.
NOT_RUN = "NOT_RUN"


@dataclass(frozen=True)
class _Held:
    # A step that waits for a person: its pipeline paused, or a connection it acts through paused
    # or disabled. It waits as _WAIT does; `on` is what the job run says it waits on.
    on: str


def advance(session: Session, run_id: uuid.UUID, waiting_alert_seconds: int = 0) -> None:
    # In the caller's transaction, which it commits. A job run another scheduler holds is left
    # to it. `waiting_alert_seconds`: how long it may wait on a person before its job's alert
    # channels hear of it; 0, never (the API's first advance, which has waited on nothing yet).
    run = _locked(session, run_id, wait=False)
    if run is None:
        return
    position = run.position
    steps = list(run.steps)
    left_out = set(run.skipped or ())
    produced: dict[str, dict] = {}
    while position < len(steps):
        # Every step of the group is asked, each tick: that is what starts them together, and
        # what queues each one's retries. The group is done when none is still going: all
        # succeeded, or the job run ends with what the others came to, never while one runs.
        group = group_at(steps, position)
        outcomes = []
        for index in group:
            step = steps[index]
            if index in left_out:
                outcomes.append((index, _DONE))
            elif step["kind"] == JobStepKind.PIPELINE.value:
                outcomes.append((index, _pipeline_step(session, run, index, step)))
            else:
                outcomes.append((index, _sql_step(session, run, index, step)))
        going = any(outcome == _WAIT for _, outcome in outcomes)
        held = [(index, outcome) for index, outcome in outcomes if isinstance(outcome, _Held)]
        over = any(isinstance(outcome, _Ended) for _, outcome in outcomes)
        if going or (held and not over):
            # Waiting on a person only when nothing of the group is still going: a step that
            # runs, or waits out a retry, will move the job run on by itself. Never beside a
            # step that has ended the job run (below): its failure would go unsaid until
            # someone resumed what holds the other.
            # A group reached on this tick starts a wait of its own, whatever the last one left.
            _note_waiting(session, run, [] if going else held, waiting_alert_seconds, fresh=position != run.position)
            break
        ended = [(index, outcome) for index, outcome in outcomes if isinstance(outcome, _Ended)]
        if ended:
            if held:
                # The held steps' queued attempts go with the job run, as a cancel's do: none
                # is left to start, once its pipeline or connection is back, for a run that ended.
                # Only while queued: one a worker claimed since this tick read it (its connection
                # back) is going, and is waited for as any step beside a failed one is.
                _cancel_steps(session, run, group, "Canceled: a step beside it ended the job run", None, queued=True)
                if _attempts_going(session, run):
                    _note_waiting(session, run, [], waiting_alert_seconds, fresh=position != run.position)
                    break
            # The alert's step: the first that failed, which is what its text starts with.
            failed = [index for index, outcome in ended if outcome.status == JobRunStatus.FAILED]
            together = _together([outcome for _, outcome in ended])
            came_to = {
                str(index): _came_to(session, run, index, steps[index], outcome)
                for index, outcome in outcomes
                if index not in left_out
            }
            _finish(
                session,
                run,
                together,
                position,
                step=(failed or [ended[0][0]])[0],
                came_to=came_to,
                # With what the steps beside the one that ended it produced: a retry leaves those
                # out, and the SQL steps after them name their values.
                outputs=_with(run, produced | _produced_beside(session, run, group)),
            )
            return
        # What the group's steps produced, kept before the next group's SQL steps are queued in
        # this same transaction: a worker that takes one finds the values it names.
        for index in group:
            if index not in left_out:
                produced[str(index)] = _produced(session, run, index, steps[index])
        position = group.stop
    if position >= len(steps):
        _finish(session, run, _Ended(JobRunStatus.SUCCEEDED, ""), position, outputs=_with(run, produced))
        return
    if position != run.position:
        session.execute(
            sa.update(JobRun)
            .where(JobRun.id == run.id, JobRun.status == JobRunStatus.RUNNING)
            .values(position=position, outputs=_with(run, produced))
            .execution_options(synchronize_session=False)
        )


def _with(run: JobRun, produced: dict[str, dict]) -> dict | None:
    return {**(run.outputs or {}), **produced} or None


def _produced_beside(session: Session, run: JobRun, group) -> dict[str, dict]:
    # What the steps of the group a job run ends at had produced: those that succeeded with
    # nothing more owed, which are the ones its retry leaves out (api/jobs._finished_beside).
    # Never a step the run itself left out: its values are the ones the run took over.
    beside = {}
    for index in group:
        step = run.steps[index]
        if index in (run.skipped or ()):
            continue
        if step["kind"] == JobStepKind.SQL.value:
            done = getattr(_latest_sql_run(session, run.id, index), "status", None) == RunStatus.SUCCEEDED
        else:
            last = _latest_pipeline_run(session, run.id, uuid.UUID(step["pipeline_id"]))
            done = last is not None and last.status == RunStatus.SUCCEEDED and not left_more(last)
        if done:
            beside[str(index)] = _produced(session, run, index, step)
    return beside


def _sum(values: list) -> int | None:
    return None if any(value is None for value in values) else sum(values)


def _produced(session: Session, run: JobRun, index: int, step: dict) -> dict:
    # What a step that succeeded hands to the SQL steps after it (#582), read once, as its group
    # ends. A pipeline step may be several runs, the parts of a capped read: their rows together,
    # from the first one's start and watermark to the last one's end and watermark. Only the runs
    # that succeeded: a failed attempt's rows were written again by its retry.
    if step["kind"] == JobStepKind.SQL.value:
        last = _latest_sql_run(session, run.id, index)
        return {
            "rows_affected": last.rows_affected if last is not None else None,
            "started_at": iso(aware(last.started_at)) if last is not None else None,
            "completed_at": iso(aware(last.completed_at)) if last is not None else None,
        }
    runs = session.scalars(
        sa.select(PipelineRun)
        .where(
            PipelineRun.job_run_id == run.id,
            PipelineRun.pipeline_id == uuid.UUID(step["pipeline_id"]),
            PipelineRun.status == RunStatus.SUCCEEDED,
        )
        .order_by(PipelineRun.queued_at, PipelineRun.id)
        .execution_options(populate_existing=True)
    ).all()
    if not runs:
        return {}
    first, final = runs[0], runs[-1]
    return {
        "rows_read": _sum([r.records_extracted for r in runs]),
        "rows_written": _sum([r.records_written for r in runs]),
        "rows_inserted": _sum([r.records_inserted for r in runs]),
        "rows_updated": _sum([r.records_updated for r in runs]),
        "rows_deleted": _sum([r.records_deleted for r in runs]),
        "started_at": iso(aware(first.started_at)),
        "completed_at": iso(aware(final.completed_at)),
        "watermark_before": first.read_from,
        "watermark_after": (final.checkpoint_data or {}).get("cursor_value"),
    }


def _came_to(session: Session, run: JobRun, index: int, step: dict, outcome) -> str:
    # What a step shows once its job run has ended: its latest attempt's own status, read after
    # the held steps' queued attempts were canceled, so the record says what the attempts say
    # until they are purged (CONFIG_ERROR, never the job run's FAILED; a held step's canceled
    # retry, never NOT_RUN). Only a step with no attempt goes by how the tick read it.
    if step["kind"] == JobStepKind.PIPELINE.value:
        last: PipelineRun | SqlStepRun | None = _latest_pipeline_run(session, run.id, uuid.UUID(step["pipeline_id"]))
    else:
        last = _latest_sql_run(session, run.id, index)
    if last is not None:
        return last.status.value
    if isinstance(outcome, _Ended):
        return outcome.status.value
    return RunStatus.SUCCEEDED.value if outcome == _DONE else NOT_RUN


def _note_waiting(session: Session, run: JobRun, held: list, alert_seconds: int, fresh: bool = False) -> None:
    # Keeps since when the job run has waited on a person, and raises one alert for a wait that
    # has lasted `alert_seconds`: such a run stays RUNNING, its job's schedule queues nothing
    # meanwhile, and nothing has failed, so no other alert would ever say so. A wait that ends
    # clears both, and the next one is another incident.
    now = datetime.now(timezone.utc)
    mine = (JobRun.id == run.id, JobRun.status == JobRunStatus.RUNNING)
    if not held:
        if run.waiting_since is not None:
            session.execute(
                sa.update(JobRun)
                .where(*mine)
                .values(waiting_since=None, waiting_alert_at=None)
                .execution_options(synchronize_session=False)
            )
        return
    if run.waiting_since is None or fresh:
        session.execute(
            sa.update(JobRun)
            .where(*mine)
            .values(waiting_since=now, waiting_alert_at=None)
            .execution_options(synchronize_session=False)
        )
        return
    if not alert_seconds or run.waiting_alert_at is not None:
        return
    if (now - aware(run.waiting_since)).total_seconds() < alert_seconds:
        return
    job = session.get(Job, run.job_id)
    if job is None:
        return
    # Inside a savepoint, as _finish's alert is: a fault in alerting never stops the job run. The
    # guard is in it too, so an alert that could not be recorded is tried again on the next tick.
    try:
        with session.begin_nested():
            raised = session.execute(
                sa.update(JobRun)
                .where(*mine, JobRun.waiting_alert_at.is_(None))
                .values(waiting_alert_at=now)
                .execution_options(synchronize_session=False)
            )
            if rows_changed(raised) != 1:
                return
            index, first = held[0]
            detail = {
                "job": {"id": str(job.id), "name": job.name},
                "job_run": {"id": str(run.id), "status": run.status.value, "step": index + 1},
            }
            text = (
                f"Ferryman: job {job.name} has waited more than {alerts.duration(alert_seconds)} "
                f"and will not go on by itself. {first.on}."
            )
            alerts.enqueue(session, job.tenant_id, alerts.JOB_WAITING, text, detail=detail)
    except Exception:
        log.exception("Job run %s: could not record its waiting alert", run.id)


def _together(ended: list[_Ended]) -> _Ended:
    # What a group's steps that didn't succeed make of the job run: failed if any of them did,
    # canceled only when a cancel is all that happened, and each one's words.
    if len(ended) == 1:
        return ended[0]
    failed = [e for e in ended if e.status == JobRunStatus.FAILED]
    said = failed or ended
    return _Ended(
        JobRunStatus.FAILED if failed else JobRunStatus.CANCELED,
        " ".join(e.message for e in ended),
        " ".join(e.reason for e in said if e.reason),
    )


_REPLACED = "Canceled: "


def _numbered(position: int, step: dict) -> str:
    return f"Step {position + 1} ({step_label(step)})"


def _latest_pipeline_run(session: Session, run_id: uuid.UUID, pipeline_id: uuid.UUID) -> PipelineRun | None:
    return session.scalar(
        latest(PipelineRun, PipelineRun.job_run_id == run_id, PipelineRun.pipeline_id == pipeline_id).execution_options(
            populate_existing=True
        )
    )


def _pipeline_step(session: Session, run: JobRun, position: int, step: dict):
    name = _numbered(position, step)
    pipeline = session.get(Pipeline, uuid.UUID(step["pipeline_id"]), populate_existing=True)
    if pipeline is None:
        message = f"{name}: the pipeline no longer exists."
        return _Ended(JobRunStatus.FAILED, message, message)
    last = _latest_pipeline_run(session, run.id, pipeline.id)
    if last is not None and last.status in ACTIVE_RUN_STATUSES:
        # Queued and no worker may take it while a connection holds its pipeline (#484).
        return _held_by_connection(session, name, pipeline) if last.status == RunStatus.QUEUED else _WAIT
    next_attempt = owed(pipeline, last)
    if next_attempt is None:
        return _ended(name, pipeline, cast(PipelineRun, last))
    # A paused pipeline holds its step, wherever the step is and whichever attempt is owed, until
    # it is resumed: nothing has failed. A disabled one is a hard stop.
    if pipeline.status == PipelineStatus.PAUSED:
        return _Held(f"{name}: its pipeline is paused")
    if pipeline.status != PipelineStatus.ACTIVE:
        message = f"{name}: the pipeline is {pipeline.status.value.lower()}."
        return _Ended(JobRunStatus.FAILED, message, message)
    # With no slot (scheduled_for NULL), as a run asked for by hand: a worker takes it at once.
    # A pause of the pipeline cancels it all the same, as owed (cancel_queued, the worker's pause
    # cancel), so the step is held. Only a retry waits out its backoff in a slot. While
    # the pipeline has a run of its own going, or a connection holds it, the step waits.
    attempt, at = next_attempt
    _insert_pipeline_run(session, pipeline, run.id, attempt=attempt, scheduled_for=at)
    return _held_by_connection(session, name, pipeline)


def _held_by_connection(session: Session, name: str, pipeline: Pipeline):
    holder = holders(session, [pipeline.id]).get(pipeline.id)
    if holder is None:
        return _WAIT
    return _Held(f"{name}: connection {holder.name} is {holder.status.value.lower()}")


def owed(pipeline: Pipeline, last: PipelineRun | None) -> tuple[int, datetime | None] | None:
    # The attempt a step is still owed, and when: its first; the next part of a capped read, a
    # restart or a move pending or not (the run that follows reads from wherever that puts it,
    # and the step is not over on a part); the
    # attempt a pause, an edit, a restart or a move canceled while it was queued (CancelCause),
    # again and at once; its pipeline's own retry, by the scheduler's one rule, after its backoff.
    # This job run queues each, so that none is queued for a job run that has ended. None: the
    # step is over, and _ended says how.
    if last is None:
        return 1, None
    if last.status == RunStatus.SUCCEEDED:
        return (1, None) if left_more(last) else None
    if last.status == RunStatus.CANCELED:
        return (last.attempt, None) if last.cancel_cause in PUT_OFF else None
    retry = retry_after(pipeline, last)
    return (retry.attempt, retry.at) if retry is not None else None


def runs_pipeline(session: Session, pipeline: Pipeline) -> tuple[str, bool] | None:
    # The job whose running job run is at this pipeline's step and has still to run it: an
    # attempt queued, or one owed that the job run queues once it may (its pipeline resumed, a
    # retry's tick). Until that job run ends, the job is what runs the pipeline, and a run asked
    # for by hand would be one run more than the step is owed (api/runs.trigger_run). With it,
    # whether a pause is what holds the step. A step under way is the caller's "run in
    # progress", and one the job run has yet to reach, or has finished, is nobody's.
    running = session.execute(
        sa.select(JobRun, Job.name)
        .join(Job, Job.id == JobRun.job_id)
        .where(JobRun.tenant_id == pipeline.tenant_id, JobRun.status == JobRunStatus.RUNNING)
        .order_by(JobRun.queued_at, JobRun.id)
    ).all()
    for run, name in running:
        if run.position >= len(run.steps):
            continue
        left_out = set(run.skipped or ())
        for index in group_at(run.steps, run.position):
            step = run.steps[index]
            if index in left_out or step.get("pipeline_id") != str(pipeline.id):
                continue
            last = _latest_pipeline_run(session, run.id, pipeline.id)
            if last is not None and last.status in ACTIVE_RUN_STATUSES:
                if last.status == RunStatus.QUEUED:
                    return name, False
            elif owed(pipeline, last) is not None:
                return name, pipeline.status == PipelineStatus.PAUSED
    return None


def named_by_running(session: Session) -> set[str]:
    # The ids of the pipelines that any job run still going names among its steps.
    running = session.scalars(sa.select(JobRun.steps).where(JobRun.status == JobRunStatus.RUNNING))
    return {step["pipeline_id"] for steps in running for step in steps if step.get("pipeline_id")}


def still_run(session: Session, pipelines: Iterable[Pipeline], named: Collection[str] | None = None) -> set[uuid.UUID]:
    # The pipelines taken out of their job and given a schedule that a job run queued before that,
    # which keeps its steps, still runs: the schedule waits, or its run would take the place of the
    # attempt that job run owes. That may be the first, held while the pipeline was paused, so its
    # latest run says nothing. One query for a list, and more only for those a job run names: a
    # caller that asks for one pipeline after another reads `named` once (named_by_running).
    scheduled = [p for p in pipelines if p.schedule_type != ScheduleType.MANUAL]
    if not scheduled:
        return set()
    if named is None:
        named = named_by_running(session)
    return {p.id for p in scheduled if str(p.id) in named and runs_pipeline(session, p) is not None}


def _ended(name: str, pipeline: Pipeline, last: PipelineRun):
    if last.status == RunStatus.SUCCEEDED:
        return _DONE
    if last.status == RunStatus.CANCELED and last.cancel_cause == CancelCause.DISABLE:
        # As a step reached while its pipeline is disabled (_pipeline_step): never a quiet cancel.
        message = f"{name}: the pipeline was disabled."
        return _Ended(JobRunStatus.FAILED, message, message)
    if last.status == RunStatus.CANCELED:
        # A cancel that leaves nothing owed: a person's, or one from before a cause was kept,
        # which says what canceled it in Ferryman's own words (api/queued.cancel_queued's
        # reasons, all "Canceled: ..."), so that it doesn't read as a person canceling it.
        what = "retry" if last.attempt > 1 else "run"
        why = (last.error_message or "").removeprefix(_REPLACED)
        if why and why != last.error_message:
            return _Ended(JobRunStatus.CANCELED, f"{name}: its {what} was canceled: {why}.")
        return _Ended(JobRunStatus.CANCELED, f"{name}: its run was canceled.")
    reason = alerts.headline(last.error_message)
    if last.status == RunStatus.FAILED:
        attempts = f"{last.attempt} {'attempt' if last.attempt == 1 else 'attempts'}"
        message = f"{name} failed after {attempts}: {reason}"
        return _Ended(JobRunStatus.FAILED, message, message)
    message = f"{name} stopped on a configuration error: {reason}"
    return _Ended(JobRunStatus.FAILED, message, message)


def _insert_pipeline_run(
    session: Session,
    pipeline: Pipeline,
    job_run_id: uuid.UUID,
    *,
    attempt: int,
    scheduled_for: datetime | None,
    status: RunStatus = RunStatus.QUEUED,
    values: dict | None = None,
) -> bool:
    # As the scheduler's insert: the statement itself asks whether a connection holds the
    # pipeline (#484), and the one-active-run index refuses it while another run is going.
    columns = {
        "id": sa.literal(uuid.uuid4(), type_=sa.Uuid),
        "tenant_id": sa.literal(pipeline.tenant_id, type_=sa.Uuid),
        "pipeline_id": Pipeline.id,
        "status": sa.literal(status, type_=PipelineRun.status.type),
        "attempt": sa.literal(attempt, type_=sa.Integer),
        "scheduled_for": sa.literal(scheduled_for, type_=sa.DateTime(timezone=True)),
        "queued_at": sa.literal(database_now(session), type_=sa.DateTime(timezone=True)),
        "job_run_id": sa.literal(job_run_id, type_=sa.Uuid),
        **{key: sa.literal(value, type_=getattr(PipelineRun, key).type) for key, value in (values or {}).items()},
    }
    conditions = [Pipeline.id == pipeline.id]
    if status == RunStatus.QUEUED:
        conditions.append(~pipeline_is_held())
    try:
        with session.begin_nested():
            inserted = session.execute(
                sa.insert(PipelineRun).from_select(
                    list(columns), sa.select(*columns.values()).where(*conditions), include_defaults=False
                )
            )
        return rows_changed(inserted) == 1
    except IntegrityError as exc:
        if not is_unique_violation(exc):
            raise
        return False


def _latest_sql_run(session: Session, run_id: uuid.UUID, position: int) -> SqlStepRun | None:
    return session.scalar(
        sa.select(SqlStepRun)
        .where(SqlStepRun.job_run_id == run_id, SqlStepRun.position == position)
        .order_by(SqlStepRun.attempt.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )


def _sql_step(session: Session, run: JobRun, position: int, step: dict):
    name = _numbered(position, step)
    last = _latest_sql_run(session, run.id, position)
    if last is None:
        _insert_sql_run(session, run, position, step, attempt=1, scheduled_for=None)
        return _sql_held(session, name, step)
    if last.status in SQL_STEP_ACTIVE_STATUSES:
        return _sql_held(session, name, step) if last.status == RunStatus.QUEUED else _WAIT
    if last.status == RunStatus.SUCCEEDED:
        return _DONE
    if last.status == RunStatus.CANCELED:
        return _Ended(JobRunStatus.CANCELED, f"{name}: its run was canceled.")
    said = f"{name} failed. Its error is on the job run's page."
    if last.status == RunStatus.FAILED:
        if last.attempt <= step.get("max_retries", 0):
            failed_at = aware(last.completed_at or last.queued_at)
            delay = step.get("retry_delay_seconds", 0) * (2 ** (last.attempt - 1))
            _insert_sql_run(
                session,
                run,
                position,
                step,
                attempt=last.attempt + 1,
                scheduled_for=failed_at + timedelta(seconds=delay),
            )
            return _sql_held(session, name, step)
        attempts = f"{last.attempt} {'attempt' if last.attempt == 1 else 'attempts'}"
        return _Ended(JobRunStatus.FAILED, f"{name} failed after {attempts}. Its error is on the step.", said)
    return _Ended(
        JobRunStatus.FAILED, f"{name} stopped on an error that a retry would repeat. Its error is on the step.", said
    )


def _sql_held(session: Session, name: str, step: dict):
    # A queued SQL step no worker takes while its connection is paused or disabled
    # (worker/sql_steps._held).
    connection = session.get(Connection, uuid.UUID(step["connection_id"]), populate_existing=True)
    if connection is None or connection.status == ConnectionStatus.ACTIVE:
        return _WAIT
    return _Held(f"{name}: connection {connection.name} is {connection.status.value.lower()}")


def _insert_sql_run(
    session: Session, run: JobRun, position: int, step: dict, *, attempt: int, scheduled_for: datetime | None
) -> None:
    session.add(
        SqlStepRun(
            tenant_id=run.tenant_id,
            job_run_id=run.id,
            position=position,
            attempt=attempt,
            connection_id=uuid.UUID(step["connection_id"]),
            status=RunStatus.QUEUED,
            scheduled_for=scheduled_for,
            queued_at=database_now(session),
        )
    )
    session.flush()


def _finish(
    session: Session,
    run: JobRun,
    ended: _Ended,
    position: int,
    step: int | None = None,
    came_to: dict[str, str] | None = None,
    outputs: dict | None = None,
) -> bool:
    # `position` is where the job run stops, its group's first step; `step` the step that ended
    # it, for the alert, when that is another of the group; `came_to` how each step of that group
    # came out (JobRun.ended_steps).
    now = datetime.now(timezone.utc)
    finished = session.execute(
        sa.update(JobRun)
        .where(JobRun.id == run.id, JobRun.status == JobRunStatus.RUNNING)
        .values(
            status=ended.status,
            position=position,
            completed_at=now,
            error_message=ended.message or None,
            ended_steps=came_to,
            **({"outputs": outputs} if outputs is not None else {}),
        )
        .execution_options(synchronize_session=False)
    )
    if rows_changed(finished) != 1:
        return False
    # Inside a savepoint, as a pipeline run's alert is: a fault in alerting loses the alert,
    # never the job run's status.
    try:
        with session.begin_nested():
            _alert(session, run, ended, position if step is None else step, now)
    except Exception:
        log.exception("Job run %s: could not record its alert", run.id)
    return True


def _alert(session: Session, run: JobRun, ended: _Ended, position: int, now: datetime) -> None:
    # One alert per incident, as a pipeline's: a job that keeps failing is quiet until a run
    # succeeds, which sends one recovery. A canceled run says nothing either way.
    job = session.get(Job, run.job_id, populate_existing=True)
    if job is None or ended.status == JobRunStatus.CANCELED:
        return
    detail = {
        "job": {"id": str(job.id), "name": job.name},
        "job_run": {"id": str(run.id), "status": ended.status.value},
    }
    if ended.status == JobRunStatus.SUCCEEDED:
        cleared = session.execute(
            sa.update(Job)
            .where(Job.id == job.id, Job.alert_failure_at.is_not(None))
            .values(alert_failure_at=None)
            .execution_options(synchronize_session=False)
        )
        if rows_changed(cleared) == 1:
            text = f"Ferryman: job {job.name} recovered; its latest run succeeded."
            alerts.enqueue(session, job.tenant_id, alerts.JOB_RECOVERED, text, detail=detail)
        return
    raised = session.execute(
        sa.update(Job)
        .where(Job.id == job.id, Job.alert_failure_at.is_(None))
        .values(alert_failure_at=now)
        .execution_options(synchronize_session=False)
    )
    if rows_changed(raised) != 1:
        return
    detail["job_run"]["step"] = position + 1
    text = f"Ferryman: job {job.name} failed. {ended.reason}"
    alerts.enqueue(session, job.tenant_id, alerts.JOB_FAILED, text, detail=detail)


def cancel_run(session: Session, run_id: uuid.UUID, reason: str, hold_seconds: float | None) -> bool:
    # In the caller's transaction. Ends the job run and the attempt of each of its current steps
    # that is queued or running, as canceling that run would; a step's retry that was still to be
    # queued is recorded canceled, so the pipeline's own retry rule finds a canceled run after the
    # failed one and queues nothing. False: the job run had already ended.
    run = _locked(session, run_id, wait=True)
    if run is None:
        return False
    group = group_at(run.steps, run.position) if run.position < len(run.steps) else ()
    _cancel_steps(session, run, group, reason, hold_seconds)
    outputs = _with(run, _produced_beside(session, run, group))
    return _finish(session, run, _Ended(JobRunStatus.CANCELED, reason), run.position, outputs=outputs)


def _cancel_steps(
    session: Session, run: JobRun, group, reason: str, hold_seconds: float | None, queued: bool = False
) -> None:
    # Ends the attempt of each of these steps that is queued or running, and every SQL step's;
    # with `queued`, only those no worker has claimed, decided in each UPDATE itself.
    now = datetime.now(timezone.utc)
    statuses = [RunStatus.QUEUED] if queued else None
    for index in group:
        step = run.steps[index]
        if step["kind"] == JobStepKind.PIPELINE.value:
            _cancel_pipeline_step(session, run, uuid.UUID(step["pipeline_id"]), reason, now, hold_seconds, statuses)
    session.execute(
        sa.update(SqlStepRun)
        .where(
            SqlStepRun.job_run_id == run.id,
            SqlStepRun.status.in_(statuses or list(SQL_STEP_ACTIVE_STATUSES)),
        )
        .values(status=RunStatus.CANCELED, completed_at=now, error_message=reason, claim_token=None, worker_id=None)
        .execution_options(synchronize_session=False)
    )


def _attempts_going(session: Session, run: JobRun) -> bool:
    pipeline_run = sa.select(PipelineRun.id).where(
        PipelineRun.job_run_id == run.id, PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES))
    )
    sql_run = sa.select(SqlStepRun.id).where(
        SqlStepRun.job_run_id == run.id, SqlStepRun.status.in_(list(SQL_STEP_ACTIVE_STATUSES))
    )
    return session.scalar(pipeline_run.limit(1)) is not None or session.scalar(sql_run.limit(1)) is not None


def _cancel_pipeline_step(
    session: Session,
    run: JobRun,
    pipeline_id: uuid.UUID,
    reason: str,
    now: datetime,
    hold_seconds: float | None,
    statuses: list[RunStatus] | None = None,
) -> None:
    canceled = list(
        session.scalars(
            sa.update(PipelineRun)
            .where(
                PipelineRun.job_run_id == run.id,
                PipelineRun.pipeline_id == pipeline_id,
                PipelineRun.status.in_(statuses or list(ACTIVE_RUN_STATUSES)),
            )
            .values(
                status=RunStatus.CANCELED,
                completed_at=now,
                **hold(now, hold_seconds),
                error_message=reason,
                claim_token=None,
                worker_id=None,
            )
            .returning(PipelineRun.id)
            .execution_options(synchronize_session=False)
        )
    )
    if canceled:
        session.execute(sa.delete(RunClaim).where(RunClaim.run_id.in_(canceled)))
        for run_id in canceled:
            alerts.record_run_finished(session, run_id)
        return
    pipeline = session.get(Pipeline, pipeline_id, populate_existing=True)
    last = _latest_pipeline_run(session, run.id, pipeline_id)
    if pipeline is None or last is None:
        return
    plan = retry_after(pipeline, last) if pipeline.status == PipelineStatus.ACTIVE else None
    if plan is not None:
        _insert_pipeline_run(
            session,
            pipeline,
            run.id,
            attempt=plan.attempt,
            scheduled_for=plan.at,
            status=RunStatus.CANCELED,
            values={"completed_at": now, "error_message": reason},
        )


def fail_stale_sql_runs(session: Session, cutoff: datetime) -> int:
    # A SQL step whose worker went silent (a crash, an OOM kill) ends FAILED: what its statement
    # did is unknown, so it is never queued again by itself. Its job run retries it only if the
    # step was given retries. Fenced on the heartbeat it read, so a beat that lands first wins.
    failed = session.execute(
        sa.update(SqlStepRun)
        .where(SqlStepRun.status == RunStatus.RUNNING, SqlStepRun.heartbeat_at < cutoff)
        .values(
            status=RunStatus.FAILED,
            completed_at=datetime.now(timezone.utc),
            error_message="The worker stopped responding while this step ran. Whether its SQL finished is not known.",
            claim_token=None,
            worker_id=None,
        )
        .execution_options(synchronize_session=False)
    )
    return rows_changed(failed)
