import logging
import uuid
from collections.abc import Callable

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from ferryman import alerts, jobs
from ferryman.api.connection_access import usable_connections
from ferryman.api.paging import DEFAULT_LIMIT, page
from ferryman.api.pipelines import _check_schedule_config, _places
from ferryman.config import Settings
from ferryman.connection_state import disabled_reason, held_reason, job_holders
from ferryman.connectors.registry import get_registry
from ferryman.db.models.connection import Connection
from ferryman.db.models.job import Job, JobRun, JobStep, SqlStepRun
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.session import database_now
from ferryman.enums import (
    ACTIVE_RUN_STATUSES,
    TERMINAL_JOB_RUN_STATUSES,
    ConnectionStatus,
    JobRunStatus,
    JobStatus,
    JobStepKind,
    PipelineStatus,
    RunStatus,
    ScheduleType,
)
from ferryman.scheduler.times import same_schedule

# Jobs (#213) and their SQL steps (#431) for the API: what a job may hold is checked here, and
# what a job run does next is ferryman.jobs', which the scheduler shares.

log = logging.getLogger(__name__)

_PIPELINE, _SQL = JobStepKind.PIPELINE.value, JobStepKind.SQL.value
# How many of a job's latest runs its own page gets with it (JobOut.recent_runs).
RECENT_RUNS = 10


def _iso(moment):
    return moment.isoformat() if moment is not None else None


def _job(session, tenant_id, job_id, lock: bool = False) -> Job:
    row = session.get(Job, job_id, with_for_update=lock, populate_existing=lock)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Job not found")
    return row


def _schedule_type(value: str) -> ScheduleType:
    try:
        schedule_type = ScheduleType(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid value: {exc}")
    if schedule_type == ScheduleType.SLA_DRIVEN:
        # An SLA is the age of one pipeline's last read; a job has several reads, or none.
        raise HTTPException(
            status_code=400, detail="A job runs on a fixed interval, at set times or by hand, never to an SLA"
        )
    return schedule_type


def _step_rows(session, job_ids) -> dict:
    # Each job's steps in order, with what a page shows of the pipeline or connection behind each
    # and the connections it acts through, in one query for a list.
    rows = session.execute(
        sa.select(JobStep, Pipeline, Connection.name)
        .outerjoin(Pipeline, Pipeline.id == JobStep.pipeline_id)
        .outerjoin(Connection, Connection.id == JobStep.connection_id)
        .where(JobStep.job_id.in_(list(job_ids)))
        .order_by(JobStep.job_id, JobStep.position)
    ).all()
    out: dict = {job_id: [] for job_id in job_ids}
    for step, pipeline, connection_name in rows:
        out[step.job_id].append((step, pipeline, connection_name))
    return out


def _ends(place) -> dict:
    # Where a pipeline step reads and writes, as its pipeline's own page says it (_places).
    if place is None:
        return {}
    reads_from, writes_to, _, _, source_name, destination_name = place
    return {
        "reads_from": reads_from,
        "writes_to": writes_to,
        "source_connection_name": source_name,
        "destination_connection_name": destination_name,
    }


def _step(step, pipeline, connection_name, places) -> dict:
    if step.kind == JobStepKind.PIPELINE:
        return {
            "kind": _PIPELINE,
            "with_previous": step.with_previous,
            "pipeline_id": str(step.pipeline_id),
            "pipeline_name": pipeline.name if pipeline is not None else None,
            "pipeline_status": pipeline.status.value if pipeline is not None else None,
            **_ends(places.get(step.pipeline_id)),
        }
    return {
        "kind": _SQL,
        "with_previous": step.with_previous,
        "name": step.name,
        "connection_id": str(step.connection_id),
        "connection_name": connection_name,
        "statement": step.statement,
        "max_retries": step.max_retries,
        "retry_delay_seconds": step.retry_delay_seconds,
    }


def _acts_through(steps) -> set[uuid.UUID]:
    used: set[uuid.UUID] = set()
    for step, pipeline, _ in steps:
        if step.kind == JobStepKind.SQL:
            used.add(step.connection_id)
        elif pipeline is not None:
            used.update((pipeline.source_config_id, pipeline.destination_config_id))
    return used


def _latest_runs(session, job_ids) -> dict:
    # One index probe per job (ix_job_runs_job_queued), as a pipeline's latest run is read.
    newest = (
        sa.select(JobRun.id)
        .where(JobRun.job_id == Job.id)
        .order_by(JobRun.queued_at.desc(), JobRun.id.desc())
        .limit(1)
        .correlate(Job)
        .scalar_subquery()
    )
    rows = session.scalars(sa.select(JobRun).where(JobRun.id.in_(sa.select(newest).where(Job.id.in_(list(job_ids))))))
    return {r.job_id: r for r in rows}


def _recent_runs(session, job_id) -> list[dict]:
    rows = session.scalars(
        sa.select(JobRun)
        .where(JobRun.job_id == job_id)
        .order_by(JobRun.queued_at.desc(), JobRun.id.desc())
        .limit(RECENT_RUNS)
    )
    return [
        {
            "id": str(r.id),
            "status": r.status.value,
            "queued_at": _iso(r.queued_at),
            "completed_at": _iso(r.completed_at),
        }
        for r in rows
    ]


def _serialize(session, actor, rows, *, whole: bool = False) -> list[dict]:
    # whole: one job for its own page, with its latest runs; a list leaves them out.
    ids = [row.id for row in rows]
    steps = _step_rows(session, ids)
    latest = _latest_runs(session, ids)
    places = _places(session, [p for job_id in ids for _, p, _ in steps[job_id] if p is not None])
    usable = usable_connections(session, actor, {c for job_id in ids for c in _acts_through(steps[job_id])})
    held = job_holders(session, ids)
    out = []
    for row in rows:
        last = latest.get(row.id)
        holder = held.get(row.id)
        at = None if holder is not None else jobs.next_run_at(row, last)
        out.append(
            {
                "id": str(row.id),
                "name": row.name,
                "description": row.description,
                "schedule_type": row.schedule_type.value,
                "schedule_config": row.schedule_config,
                "status": row.status.value,
                "steps": [_step(step, pipeline, name, places) for step, pipeline, name in steps[row.id]],
                "last_run": (
                    {
                        "id": str(last.id),
                        "status": last.status.value,
                        "queued_at": _iso(last.queued_at),
                        "completed_at": _iso(last.completed_at),
                        "error_message": last.error_message,
                        "waiting_since": _iso(last.waiting_since) if last.status == JobRunStatus.RUNNING else None,
                    }
                    if last is not None
                    else None
                ),
                "next_run_at": _iso(at),
                "held_by": (
                    {"connection_id": str(holder.id), "connection_name": holder.name, "state": holder.status.value}
                    if holder is not None
                    else None
                ),
                "failing_since": _iso(row.alert_failure_at),
                "recent_runs": _recent_runs(session, row.id) if whole else None,
                "usable": all(usable.get(str(c), True) for c in _acts_through(steps[row.id])),
                "created_at": _iso(row.created_at),
                "updated_at": _iso(row.updated_at),
            }
        )
    return out


def list_jobs(session, actor) -> list[dict]:
    rows = session.scalars(sa.select(Job).where(Job.tenant_id == actor.tenant_id).order_by(Job.name)).all()
    return _serialize(session, actor, rows)


def get_job(session, actor, job_id) -> dict:
    return _serialize(session, actor, [_job(session, actor.tenant_id, job_id)], whole=True)[0]


def connections_of(session, tenant_id, job_id) -> set[uuid.UUID]:
    # The connections a job acts through: both of each pipeline step's, and each SQL step's.
    # Running or changing the job needs the use of every one. An unknown job has none, and is
    # left to the service's 404.
    row = session.get(Job, job_id)
    if row is None or row.tenant_id != tenant_id:
        return set()
    return _acts_through(_step_rows(session, [job_id])[job_id])


def lock_job(session, tenant_id, job_id) -> None:
    # Taken by a route before it reads the job's steps to decide what the caller may do, and
    # held until the service commits: the steps it judged are the ones the save replaces.
    _job(session, tenant_id, job_id, lock=True)


def connections_of_run(session, tenant_id, run_id) -> set[uuid.UUID]:
    # The connections a job run acts through, by the steps it was queued with, which an edit of
    # its job since doesn't change. One deleted since is left out. An unknown run has none, and
    # is left to the service's 404.
    run = session.get(JobRun, run_id)
    if run is None or run.tenant_id != tenant_id:
        return set()
    used = _runs_act_through(session, tenant_id, [run])[run.id]
    if not used:
        return used
    return set(session.scalars(sa.select(Connection.id).where(Connection.id.in_(used))))


def _runs_act_through(session, tenant_id, runs) -> dict:
    pipeline_ids = {uuid.UUID(step["pipeline_id"]) for run in runs for step in run.steps if step["kind"] == _PIPELINE}
    ends: dict = {}
    if pipeline_ids:
        for pipeline_id, source, destination in session.execute(
            sa.select(Pipeline.id, Pipeline.source_config_id, Pipeline.destination_config_id).where(
                Pipeline.tenant_id == tenant_id, Pipeline.id.in_(pipeline_ids)
            )
        ):
            ends[str(pipeline_id)] = (source, destination)
    out: dict = {}
    for run in runs:
        used = out.setdefault(run.id, set())
        for step in run.steps:
            if step["kind"] == _SQL:
                used.add(uuid.UUID(step["connection_id"]))
            else:
                used.update(ends.get(step["pipeline_id"], ()))
    return out


def connections_named(session, tenant_id, steps) -> set[uuid.UUID]:
    # The same for the steps a request sends. An unknown pipeline names none: the service
    # refuses it.
    used = {step.connection_id for step in steps if step.kind == _SQL}
    pipeline_ids = [step.pipeline_id for step in steps if step.kind == _PIPELINE]
    if pipeline_ids:
        for source, destination in session.execute(
            sa.select(Pipeline.source_config_id, Pipeline.destination_config_id).where(
                Pipeline.tenant_id == tenant_id, Pipeline.id.in_(pipeline_ids)
            )
        ):
            used.update((source, destination))
    return used


def writes_sql(session, tenant_id, job_id, steps) -> bool:
    # Whether saving these steps puts SQL on a connection that the job doesn't already run there
    # (jobs:sql): a statement that is new or changed, moved to another connection, there once
    # more than before, or given more retries than its author gave it, each of which runs it
    # once more. Reordering steps, renaming one and lowering its retries are not. Read under the
    # job's lock (lock_job), so the steps compared are the ones the save replaces.
    stored: dict = {}
    if job_id is not None:
        for connection_id, statement, max_retries in session.execute(
            sa.select(JobStep.connection_id, JobStep.statement, JobStep.max_retries)
            .join(Job, Job.id == JobStep.job_id)
            .where(JobStep.job_id == job_id, Job.tenant_id == tenant_id, JobStep.kind == JobStepKind.SQL)
        ):
            stored.setdefault((connection_id, statement), []).append(max_retries)
    sent: dict = {}
    for step in steps:
        if step.kind == _SQL:
            sent.setdefault((step.connection_id, step.statement), []).append(step.max_retries or 0)
    for pair, retries in sent.items():
        # Copies of one statement are matched most retries first, so moving them changes nothing.
        had = sorted(stored.get(pair, []), reverse=True)
        if len(retries) > len(had) or any(now > before for now, before in zip(sorted(retries, reverse=True), had)):
            return True
    return False


def _check_steps(session, tenant_id, steps, job_id=None) -> None:
    if steps and steps[0].with_previous:
        raise HTTPException(status_code=400, detail="The first step has no step before it to run beside")
    pipeline_ids = [step.pipeline_id for step in steps if step.kind == _PIPELINE]
    if len(set(pipeline_ids)) != len(pipeline_ids):
        raise HTTPException(status_code=400, detail="A pipeline can be a step of a job only once")
    # Locked, in id order, and read again: a pipeline's edit holds the same lock while it checks
    # that it is no job's step, so a schedule of its own and a place in a job never both commit.
    pipelines = {
        p.id: p
        for p in session.scalars(
            sa.select(Pipeline)
            .where(Pipeline.tenant_id == tenant_id, Pipeline.id.in_(pipeline_ids))
            .order_by(Pipeline.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    for pipeline_id in pipeline_ids:
        pipeline = pipelines.get(pipeline_id)
        if pipeline is None:
            raise HTTPException(status_code=400, detail=f"Unknown pipeline: {pipeline_id}")
        if pipeline.schedule_type != ScheduleType.MANUAL:
            # Two schedules for one pipeline: its own would start it between the job's steps.
            raise HTTPException(
                status_code=400,
                detail=f"Pipeline '{pipeline.name}' runs on its own schedule. "
                "Set its schedule to Manual before making it a step of a job.",
            )
    taken = session.execute(
        sa.select(Pipeline.name, Job.name)
        .join(JobStep, JobStep.pipeline_id == Pipeline.id)
        .join(Job, Job.id == JobStep.job_id)
        .where(JobStep.pipeline_id.in_(pipeline_ids), JobStep.job_id != job_id if job_id is not None else sa.true())
    ).first()
    if taken is not None:
        raise HTTPException(status_code=409, detail=f"Pipeline '{taken[0]}' is already a step of the job '{taken[1]}'")
    registry = get_registry()
    for step in steps:
        if step.kind != _SQL:
            continue
        connection = session.get(Connection, step.connection_id)
        if connection is None or connection.tenant_id != tenant_id:
            raise HTTPException(status_code=400, detail=f"Unknown connection: {step.connection_id}")
        if "destination" not in connection.roles:
            raise HTTPException(
                status_code=400, detail=f"'{connection.name}' is not a destination: a SQL step runs on one"
            )
        if connection.status == ConnectionStatus.DISABLED:
            raise HTTPException(status_code=409, detail=disabled_reason(connection))
        try:
            destination = registry.get_destination(connection.connector)
        except KeyError:
            raise HTTPException(status_code=400, detail=f"Unknown destination connector: {connection.connector}")
        if not destination.runs_sql:
            raise HTTPException(
                status_code=400,
                detail=f"A SQL step can't run on '{connection.name}': "
                f"{destination.display_name or destination.name} doesn't run SQL",
            )


def _write_steps(session, job_id, steps) -> None:
    session.execute(sa.delete(JobStep).where(JobStep.job_id == job_id))
    for position, step in enumerate(steps):
        if step.kind == _PIPELINE:
            session.add(
                JobStep(
                    job_id=job_id,
                    position=position,
                    kind=JobStepKind.PIPELINE,
                    pipeline_id=step.pipeline_id,
                    with_previous=step.with_previous,
                )
            )
        else:
            session.add(
                JobStep(
                    job_id=job_id,
                    position=position,
                    kind=JobStepKind.SQL,
                    name=step.name,
                    connection_id=step.connection_id,
                    statement=step.statement,
                    max_retries=step.max_retries,
                    retry_delay_seconds=step.retry_delay_seconds,
                    with_previous=step.with_previous,
                )
            )


def _commit(session) -> None:
    # The two unique indexes decide, whatever the checks above read: a name taken, or a pipeline
    # another job took since.
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if "uix_job_step_pipeline" in str(exc.orig) or "job_steps.pipeline_id" in str(exc.orig):
            raise HTTPException(status_code=409, detail="One of these pipelines is already a step of another job")
        raise HTTPException(status_code=409, detail="A job with this name already exists")


def create_job(session, actor, payload) -> dict:
    schedule_type = _schedule_type(payload.schedule_type)
    _check_schedule_config(schedule_type, payload.schedule_config)
    _check_steps(session, actor.tenant_id, payload.steps)
    row = Job(
        tenant_id=actor.tenant_id,
        name=payload.name,
        description=payload.description,
        schedule_type=schedule_type,
        schedule_config=payload.schedule_config,
        status=JobStatus.ACTIVE,
    )
    session.add(row)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="A job with this name already exists")
    _write_steps(session, row.id, payload.steps)
    _commit(session)
    return get_job(session, actor, row.id)


def update_job(session, actor, job_id, payload) -> dict:
    # A run under way keeps the steps it was queued with: an edit changes the next one.
    row = _job(session, actor.tenant_id, job_id, lock=True)
    patch = payload.model_dump(exclude_unset=True)
    schedule_type = _schedule_type(patch["schedule_type"]) if "schedule_type" in patch else row.schedule_type
    schedule_config = patch.get("schedule_config", row.schedule_config)
    _check_schedule_config(schedule_type, schedule_config, row.schedule_config)
    if "steps" in patch:
        _check_steps(session, actor.tenant_id, payload.steps, job_id=row.id)
        _write_steps(session, row.id, payload.steps)
    if schedule_type == ScheduleType.TIME_OF_DAY and (
        row.schedule_type != schedule_type or not same_schedule(schedule_config, row.schedule_config)
    ):
        # As a pipeline's: only set times from here on are run.
        row.schedule_since = database_now(session)
    row.schedule_type = schedule_type
    row.schedule_config = schedule_config
    if "name" in patch:
        row.name = patch["name"]
    if "description" in patch:
        row.description = patch["description"]
    _commit(session)
    return get_job(session, actor, row.id)


_ACTIVE, _PAUSED = JobStatus.ACTIVE, JobStatus.PAUSED
# As a pipeline's: repeating an action is not an error.
_TRANSITIONS = {"pause": _PAUSED, "resume": _ACTIVE}


def set_status(session, actor, job_id, action: str) -> dict:
    # A pause stops the schedule. A run under way carries on, and Run now still works, as for a
    # paused pipeline.
    row = _job(session, actor.tenant_id, job_id, lock=True)
    row.status = _TRANSITIONS[action]
    session.commit()
    return get_job(session, actor, row.id)


def delete_job(session, tenant_id, job_id) -> None:
    row = _job(session, tenant_id, job_id, lock=True)
    running = session.scalar(sa.select(JobRun.id).where(JobRun.job_id == row.id, JobRun.status == JobRunStatus.RUNNING))
    if running is not None:
        raise HTTPException(status_code=409, detail="Cannot delete a job while a run of it is in progress")
    # Children are removed explicitly: no foreign key here has an ON DELETE CASCADE. Its
    # pipelines, and the runs they made as its steps, stay.
    runs = sa.select(JobRun.id).where(JobRun.job_id == row.id)
    session.execute(
        sa.update(PipelineRun)
        .where(PipelineRun.job_run_id.in_(runs))
        .values(job_run_id=None)
        .execution_options(synchronize_session=False)
    )
    session.execute(sa.delete(SqlStepRun).where(SqlStepRun.job_run_id.in_(runs)))
    session.execute(sa.delete(JobRun).where(JobRun.job_id == row.id))
    session.execute(sa.delete(JobStep).where(JobStep.job_id == row.id))
    session.delete(row)
    session.commit()


def _attempts(session, runs) -> tuple[dict, dict, dict]:
    # Every attempt at every step of a page of job runs, in two queries: a pipeline step's by
    # (job run, pipeline), a SQL step's by (job run, position). And each pipeline step's latest
    # run itself, which is what its job run reads to decide what the step is owed (jobs.owed).
    ids = [run.id for run in runs]
    by_pipeline: dict = {}
    by_position: dict = {}
    latest: dict = {}
    if not ids:
        return by_pipeline, by_position, latest
    for r in session.scalars(
        sa.select(PipelineRun).where(PipelineRun.job_run_id.in_(ids)).order_by(PipelineRun.queued_at, PipelineRun.id)
    ):
        latest[(r.job_run_id, str(r.pipeline_id))] = r
        by_pipeline.setdefault((r.job_run_id, str(r.pipeline_id)), []).append(
            {
                "run_id": str(r.id),
                "attempt": r.attempt,
                "status": r.status.value,
                "scheduled_for": _iso(r.scheduled_for),
                "queued_at": _iso(r.queued_at),
                "started_at": _iso(r.started_at),
                "completed_at": _iso(r.completed_at),
                # Its first line: the whole of it is on the run's own page.
                "error_message": alerts.headline(r.error_message) if r.error_message else None,
                "rows_affected": None,
                "rows_read": r.records_extracted,
                "rows_written": r.records_written,
            }
        )
    for s in session.scalars(
        sa.select(SqlStepRun).where(SqlStepRun.job_run_id.in_(ids)).order_by(SqlStepRun.position, SqlStepRun.attempt)
    ):
        by_position.setdefault((s.job_run_id, s.position), []).append(
            {
                "run_id": None,
                "attempt": s.attempt,
                "status": s.status.value,
                "scheduled_for": _iso(s.scheduled_for),
                "queued_at": _iso(s.queued_at),
                "started_at": _iso(s.started_at),
                "completed_at": _iso(s.completed_at),
                "error_message": s.error_message,
                "rows_affected": s.rows_affected,
            }
        )
    return by_pipeline, by_position, latest


def _waits(session, tenant_id, runs, latest) -> tuple[Callable[[JobRun, dict, list[dict]], str | None], dict]:
    # Why a step of a job run still going has not started, when that is something only a person
    # ends: its pipeline paused, or a connection it acts through paused or disabled. Two queries
    # for a page of runs, none when no run is going. With it, those runs' pipelines.
    going = [run for run in runs if run.status == JobRunStatus.RUNNING]
    pipelines: dict = {}
    connections: dict = {}
    if going:
        ids = {uuid.UUID(s["pipeline_id"]) for run in going for s in run.steps if s["kind"] == _PIPELINE}
        if ids:
            for p in session.scalars(sa.select(Pipeline).where(Pipeline.tenant_id == tenant_id, Pipeline.id.in_(ids))):
                pipelines[str(p.id)] = p
        used = {uuid.UUID(s["connection_id"]) for run in going for s in run.steps if s["kind"] == _SQL}
        for p in pipelines.values():
            used.update((p.source_config_id, p.destination_config_id))
        if used:
            for c in session.scalars(
                sa.select(Connection).where(Connection.id.in_(used), Connection.status != ConnectionStatus.ACTIVE)
            ):
                connections[c.id] = f"Connection {c.name} is {c.status.value.lower()}"

    def waits(run, step, attempts) -> str | None:
        if step["kind"] == _SQL:
            # Only one that is queued, or still to be: a connection holds nothing that has run.
            queued = not attempts or attempts[-1]["status"] == RunStatus.QUEUED.value
            return connections.get(uuid.UUID(step["connection_id"])) if queued else None
        pipeline = pipelines.get(step["pipeline_id"])
        last = latest.get((run.id, step["pipeline_id"]))
        if pipeline is None or (last is not None and last.status in ACTIVE_RUN_STATUSES - {RunStatus.QUEUED}):
            return None
        if last is not None and last.status == RunStatus.QUEUED:
            return connections.get(pipeline.source_config_id) or connections.get(pipeline.destination_config_id)
        # As its job run decides it (jobs._pipeline_step): an attempt still owed is held while the
        # pipeline is paused; a step with nothing owed is over, whatever its pipeline's status.
        if jobs.owed(pipeline, last) is None:
            return None
        if pipeline.status == PipelineStatus.PAUSED:
            return "Its pipeline is paused"
        return connections.get(pipeline.source_config_id) or connections.get(pipeline.destination_config_id)

    return waits, pipelines


def _step_status(run, index: int, attempts: list[dict]) -> str:
    # Not this run's: before the step a person had it start from, or done in the run it retries.
    if index < run.start_position or index in (run.skipped or ()):
        return "SKIPPED"
    if attempts:
        return attempts[-1]["status"]
    # It has none: they were purged with the pipeline's old runs (retention.purge_runs), or it
    # never started (its pipeline paused, or disabled). The job run's own row says how it went:
    # past it, or ended on it, where each step of the group is as the run recorded it
    # (ended_steps). A run with no record (a person's cancel, one from before the record) doesn't
    # say which step ended it, so each without attempts shows how the run ended.
    if index < run.position:
        return "SUCCEEDED"
    if run.ended_steps and str(index) in run.ended_steps:
        return run.ended_steps[str(index)]
    if index in jobs.group_at(run.steps, run.position) and run.status in (JobRunStatus.FAILED, JobRunStatus.CANCELED):
        return run.status.value
    return "NOT_RUN" if run.status in TERMINAL_JOB_RUN_STATUSES else "PENDING"


_RETRIED = (JobRunStatus.FAILED, JobRunStatus.CANCELED)


def _same_shape(then: list[dict], now: list[dict]) -> bool:
    # Whether a run's copy of the steps and the job's steps now are the same steps in the same
    # order and groups: a step's position then is its position now. A SQL step is told by its
    # name, the one thing of it a fix leaves alone: its text and connection may differ, which is
    # the fix a retry is for, and two SQL steps that changed places are not the same steps.
    # Two SQL steps of one name can't be told apart at all, so such steps are never the same.
    for steps in (then, now):
        names = [step.get("name") for step in steps if step["kind"] != _PIPELINE]
        if len(set(names)) != len(names):
            return False
    return len(then) == len(now) and all(
        a["kind"] == b["kind"]
        and bool(a.get("with_previous")) == bool(b.get("with_previous"))
        and a.get("pipeline_id") == b.get("pipeline_id")
        and a.get("name") == b.get("name")
        for a, b in zip(then, now, strict=True)
    )


def _retry_problem(session, run, latest: dict | None = None) -> str | None:
    # Why a run can't be retried from the step it stopped at; None when it can. Only a job's
    # latest run: after a newer one, the steps before the failed one are no longer the load the
    # rest would follow. `latest`: its job's latest run, when the caller has read it already.
    if run.status not in _RETRIED:
        return "Only a job run that failed or was canceled can be retried"
    newest = (latest if latest is not None else _latest_runs(session, [run.job_id])).get(run.job_id)
    if newest is None or newest.id != run.id:
        return "The job has run since. Run it from a step instead."
    if not _same_shape(run.steps, jobs.snapshot(session, run.job_id)):
        return "The job's steps have changed since this run. Run it from a step instead."
    return None


def _run_places(session, tenant_id, runs) -> dict:
    # Where the pipeline steps of a page of runs read and write, as their pipelines stand now: a
    # pipeline's route never changes, and one since deleted has none.
    ids = {uuid.UUID(s["pipeline_id"]) for run in runs for s in run.steps if s["kind"] == _PIPELINE}
    if not ids:
        return {}
    pipelines = session.scalars(sa.select(Pipeline).where(Pipeline.tenant_id == tenant_id, Pipeline.id.in_(ids))).all()
    return {str(pipeline_id): place for pipeline_id, place in _places(session, pipelines).items()}


def _retryable(session, runs) -> set[uuid.UUID]:
    # One read of each job's latest run for the page: only that run can be retried.
    ended = [run for run in runs if run.status in _RETRIED]
    if not ended:
        return set()
    latest = _latest_runs(session, list({run.job_id for run in ended}))
    return {run.id for run in ended if _retry_problem(session, run, latest) is None}


def _serialize_runs(session, actor, runs) -> list[dict]:
    # usable: whether the caller may use every connection the run acts through, by the steps it
    # was queued with, which is what canceling it asks (connections_of_run).
    through = _runs_act_through(session, actor.tenant_id, runs)
    usable = usable_connections(session, actor, set().union(*through.values()))
    names = dict(session.execute(sa.select(Job.id, Job.name).where(Job.id.in_({run.job_id for run in runs}))).all())
    by_pipeline, by_position, latest = _attempts(session, runs)
    waits, pipelines = _waits(session, actor.tenant_id, runs, latest)
    retryable = _retryable(session, runs)
    places = _run_places(session, actor.tenant_id, runs)
    out = []
    for run in runs:
        steps = []
        for index, step in enumerate(run.steps):
            if step["kind"] == _PIPELINE:
                attempts = by_pipeline.get((run.id, step["pipeline_id"]), [])
            else:
                attempts = by_position.get((run.id, index), [])
                if not usable.get(step["connection_id"], False):
                    # The database's own words can quote a row, so they are for whoever may use
                    # the connection the SQL ran on: nobody, once it is deleted.
                    attempts = [
                        {**a, "error_message": None, "error_hidden": a["error_message"] is not None} for a in attempts
                    ]
            status = _step_status(run, index, attempts)
            # A step left out is not one the run is on: it waits on nothing.
            current = (
                run.status == JobRunStatus.RUNNING
                and status != "SKIPPED"
                and index in jobs.group_at(run.steps, run.position)
            )
            if current and status == RunStatus.SUCCEEDED.value and step["kind"] == _PIPELINE:
                # A capped run that stopped at its cap: the step is still going until a run has
                # read to the end (jobs.owed).
                pipeline = pipelines.get(step["pipeline_id"])
                last = latest.get((run.id, step["pipeline_id"]))
                if pipeline is not None and jobs.owed(pipeline, last) is not None:
                    status = RunStatus.RUNNING.value
            steps.append(
                {
                    **step,
                    **(_ends(places.get(step["pipeline_id"])) if step["kind"] == _PIPELINE else {}),
                    "with_previous": bool(step.get("with_previous")),
                    "status": status,
                    "waiting_on": waits(run, step, attempts) if current else None,
                    "attempts": attempts,
                }
            )
        out.append(
            {
                "id": str(run.id),
                "job_id": str(run.job_id),
                "job_name": names.get(run.job_id, ""),
                "status": run.status.value,
                "current_step": run.position + 1 if run.status == JobRunStatus.RUNNING else None,
                "start_step": run.start_position + 1,
                "retry_of": str(run.retry_of) if run.retry_of else None,
                "can_retry": run.id in retryable,
                # Where retry_run would begin, which the page says: never worked out from the
                # steps' statuses, which don't show a capped step that still owes a part.
                "retry_step": run.position + 1 if run.id in retryable else None,
                "scheduled_for": _iso(run.scheduled_for),
                "queued_at": _iso(run.queued_at),
                "completed_at": _iso(run.completed_at),
                "error_message": run.error_message,
                "usable": all(usable.get(str(c), True) for c in through[run.id]),
                "waiting_since": _iso(run.waiting_since) if run.status == JobRunStatus.RUNNING else None,
                "steps": steps,
            }
        )
    return out


def list_runs(session, actor, job_id, limit=DEFAULT_LIMIT, offset=0) -> dict:
    _job(session, actor.tenant_id, job_id)
    limit, offset = page(limit, offset)
    total = session.scalar(sa.select(sa.func.count()).select_from(JobRun).where(JobRun.job_id == job_id))
    runs = session.scalars(
        sa.select(JobRun)
        .where(JobRun.job_id == job_id)
        .order_by(JobRun.queued_at.desc(), JobRun.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return {"items": _serialize_runs(session, actor, runs), "total": total or 0}


def _run(session, tenant_id, run_id) -> JobRun:
    run = session.get(JobRun, run_id, populate_existing=True)
    if run is None or run.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Job run not found")
    return run


def get_run(session, actor, run_id) -> dict:
    return _serialize_runs(session, actor, [_run(session, actor.tenant_id, run_id)])[0]


def _start(session, job, **how) -> uuid.UUID:
    # Nor while a connection one of its steps acts through is paused or disabled, as a pipeline's
    # Run now (#484): the run would only wait at that step. Only the friendly answer: a pause
    # that commits after this read finds a run that waits there.
    holder = job_holders(session, [job.id]).get(job.id)
    if holder is not None:
        session.rollback()
        raise HTTPException(status_code=409, detail=held_reason(holder))
    # The read first is more than the friendly answer: an insert beside a run the scheduler is
    # ending would wait on that run's row while holding the job's, and the scheduler, holding the
    # run's, waits on the job's to record its alert (jobs._alert). A read waits on nothing.
    going = session.scalar(sa.select(JobRun.id).where(JobRun.job_id == job.id, JobRun.status == JobRunStatus.RUNNING))
    run_id = None if going is not None else jobs.queue_run(session, job, **how)
    if run_id is None:
        session.rollback()
        raise HTTPException(status_code=409, detail="A run of this job is already in progress")
    session.commit()
    # Its first step now, not on the scheduler's next tick. A failure here is the scheduler's to
    # try again: the run is queued.
    try:
        jobs.advance(session, run_id)
        session.commit()
    except Exception:
        log.exception("Job run %s: could not start its first step", run_id)
        session.rollback()
    return run_id


def trigger_run(session, actor, job_id, from_step: int | None = None) -> dict:
    # Locked so two requests serialize; the one-running-run index is what holds against the
    # scheduler. A paused job still runs when asked, as a paused pipeline does.
    # from_step, from 1: the run begins there and the steps before it are not its own. Only a
    # step that starts a group: one beside another has no start of its own.
    row = _job(session, actor.tenant_id, job_id, lock=True)
    start = 0
    if from_step is not None:
        steps = jobs.snapshot(session, row.id)
        start = from_step - 1
        if start >= len(steps):
            raise HTTPException(status_code=400, detail=f"The job has no step {from_step}")
        if steps[start]["with_previous"]:
            raise HTTPException(
                status_code=400,
                detail=f"Step {from_step} runs beside the step before it. Start from the first of them.",
            )
    return get_run(session, actor, _start(session, row, start=start))


def job_of_run(session, tenant_id, run_id) -> uuid.UUID:
    return _run(session, tenant_id, run_id).job_id


def retry_run(session, actor, run_id) -> dict:
    # A new run of the job as it is now, from the step this one stopped at, leaving out the steps
    # beside it that had finished. Under the job's lock, which an edit of its steps takes too.
    run = _run(session, actor.tenant_id, run_id)
    row = _job(session, actor.tenant_id, run.job_id, lock=True)
    run = _run(session, actor.tenant_id, run_id)
    problem = _retry_problem(session, run)
    if problem is not None:
        raise HTTPException(status_code=409, detail=problem)
    return get_run(
        session,
        actor,
        _start(
            session, row, start=run.position, skipped=_finished_beside(session, actor.tenant_id, run), retry_of=run.id
        ),
    )


def _finished_beside(session, tenant_id, run) -> set[int]:
    # The steps of the group a run stopped at that a retry leaves out: those it had already left
    # out, and those whose last attempt succeeded with nothing more owed (a capped read that
    # stopped at its cap is run again, and carries on from its checkpoint). A step whose attempts
    # are gone is run again.
    _, by_position, latest = _attempts(session, [run])
    done = set()
    for index in jobs.group_at(run.steps, run.position):
        step = run.steps[index]
        if index in (run.skipped or ()):
            done.add(index)
        elif step["kind"] == _PIPELINE:
            last = latest.get((run.id, step["pipeline_id"]))
            pipeline = session.get(Pipeline, uuid.UUID(step["pipeline_id"]))
            if last is not None and last.status == RunStatus.SUCCEEDED:
                if pipeline is None or pipeline.tenant_id != tenant_id or jobs.owed(pipeline, last) is None:
                    done.add(index)
        else:
            attempts = by_position.get((run.id, index), [])
            if attempts and attempts[-1]["status"] == RunStatus.SUCCEEDED.value:
                done.add(index)
    return done


def cancel_run(session, actor, run_id) -> dict:
    _run(session, actor.tenant_id, run_id)
    if not jobs.cancel_run(session, run_id, f"Canceled by {actor.label}", Settings().stale_claim_threshold_seconds):
        session.rollback()
        raise HTTPException(status_code=409, detail="The job run has already finished")
    session.commit()
    return get_run(session, actor, run_id)
