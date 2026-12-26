import logging
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Sequence

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ferryman import alerts, jobs, parameters
from ferryman.api.connection_access import usable_connections
from ferryman.api.lookup import conflict, get_in_tenant
from ferryman.api.paging import DEFAULT_LIMIT, page
from ferryman.api.pipelines import _check_retries, _check_schedule_config, _places, lock_connections
from ferryman.api.principal import Principal
from ferryman.api.schemas import JobCreate, JobUpdate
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
from ferryman.latest import latest_of_each, newest_first
from ferryman.scheduler.times import same_schedule
from ferryman.utc import iso

# Jobs (#213) and their SQL steps (#431) for the API: what a job may hold is checked here, and
# what a job run does next is ferryman.jobs', which the scheduler shares.

log = logging.getLogger(__name__)

_PIPELINE, _SQL = JobStepKind.PIPELINE.value, JobStepKind.SQL.value
# How many of a job's latest runs its own page gets with it (JobOut.recent_runs).
RECENT_RUNS = 10


def _job(db: Session, tenant_id: uuid.UUID, job_id: uuid.UUID, lock: bool = False) -> Job:
    return get_in_tenant(db, Job, job_id, tenant_id, "Job", lock=lock)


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


def _step_rows(db: Session, job_ids: Iterable[uuid.UUID]) -> dict:
    # Each job's steps in order, with what a page shows of the pipeline or connection behind each
    # and the connections it acts through, in one query for a list.
    rows = db.execute(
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


def _step(step, pipeline: Pipeline | None, connection_name, places) -> dict:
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


def _latest_runs(db: Session, job_ids: Iterable[uuid.UUID]) -> dict:
    # One index probe per job (ix_job_runs_job_queued), as a pipeline's latest run is read.
    newest = latest_of_each(JobRun, JobRun.job_id, Job)
    rows = db.scalars(sa.select(JobRun).where(JobRun.id.in_(sa.select(newest).where(Job.id.in_(list(job_ids))))))
    return {r.job_id: r for r in rows}


def _recent_runs(db: Session, job_id: uuid.UUID) -> list[dict]:
    rows = db.scalars(
        sa.select(JobRun).where(JobRun.job_id == job_id).order_by(*newest_first(JobRun)).limit(RECENT_RUNS)
    )
    return [
        {
            "id": str(r.id),
            "status": r.status.value,
            "queued_at": iso(r.queued_at),
            "completed_at": iso(r.completed_at),
        }
        for r in rows
    ]


def _serialize(db: Session, actor: Principal, rows, *, whole: bool = False) -> list[dict]:
    # whole: one job for its own page, with its latest runs; a list leaves them out.
    ids = [row.id for row in rows]
    steps = _step_rows(db, ids)
    latest = _latest_runs(db, ids)
    places = _places(db, [p for job_id in ids for _, p, _ in steps[job_id] if p is not None])
    usable = usable_connections(db, actor, {c for job_id in ids for c in _acts_through(steps[job_id])})
    held = job_holders(db, ids)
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
                "parameters": row.parameters or [],
                "last_run": (
                    {
                        "id": str(last.id),
                        "status": last.status.value,
                        "queued_at": iso(last.queued_at),
                        "completed_at": iso(last.completed_at),
                        "error_message": last.error_message,
                        "waiting_since": iso(last.waiting_since) if last.status == JobRunStatus.RUNNING else None,
                    }
                    if last is not None
                    else None
                ),
                "next_run_at": iso(at),
                "held_by": (
                    {"connection_id": str(holder.id), "connection_name": holder.name, "state": holder.status.value}
                    if holder is not None
                    else None
                ),
                "failing_since": iso(row.alert_failure_at),
                "recent_runs": _recent_runs(db, row.id) if whole else None,
                "usable": all(usable.get(str(c), True) for c in _acts_through(steps[row.id])),
                "created_at": iso(row.created_at),
                "updated_at": iso(row.updated_at),
            }
        )
    return out


def list_jobs(db: Session, actor: Principal) -> list[dict]:
    rows = db.scalars(sa.select(Job).where(Job.tenant_id == actor.tenant_id).order_by(Job.name)).all()
    return _serialize(db, actor, rows)


def get_job(db: Session, actor: Principal, job_id: uuid.UUID) -> dict:
    return _serialize(db, actor, [_job(db, actor.tenant_id, job_id)], whole=True)[0]


def connections_of(db: Session, tenant_id: uuid.UUID, job_id: uuid.UUID) -> set[uuid.UUID]:
    # The connections a job acts through: both of each pipeline step's, and each SQL step's.
    # Running or changing the job needs the use of every one. An unknown job has none, and is
    # left to the service's 404.
    row = db.get(Job, job_id)
    if row is None or row.tenant_id != tenant_id:
        return set()
    return _acts_through(_step_rows(db, [job_id])[job_id])


def lock_sql_connections(db: Session, actor: Principal, steps) -> None:
    # As a pipeline's create locks its two (lock_connections), and before the save locks its
    # pipelines: an edit that ends a connection's use as a destination, or its delete, holds the
    # same lock while it looks for the SQL steps on it, so it and a step's save never both commit.
    lock_connections(db, actor, [step.connection_id for step in steps if step.kind == _SQL])


def lock_job(db: Session, tenant_id: uuid.UUID, job_id: uuid.UUID) -> None:
    # Taken by a route before it reads the job's steps to decide what the caller may do, and
    # held until the service commits: the steps it judged are the ones the save replaces.
    _job(db, tenant_id, job_id, lock=True)


def connections_of_run(db: Session, tenant_id: uuid.UUID, run_id: uuid.UUID) -> set[uuid.UUID]:
    # The connections a job run acts through, by the steps it was queued with, which an edit of
    # its job since doesn't change. One deleted since is left out. An unknown run has none, and
    # is left to the service's 404.
    run = db.get(JobRun, run_id)
    if run is None or run.tenant_id != tenant_id:
        return set()
    used = _runs_act_through(db, tenant_id, [run])[run.id]
    if not used:
        return used
    return set(db.scalars(sa.select(Connection.id).where(Connection.id.in_(used))))


def _runs_act_through(db: Session, tenant_id: uuid.UUID, runs: Sequence[JobRun]) -> dict:
    pipeline_ids = {uuid.UUID(step["pipeline_id"]) for run in runs for step in run.steps if step["kind"] == _PIPELINE}
    ends: dict = {}
    if pipeline_ids:
        for pipeline_id, source, destination in db.execute(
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


def connections_named(db: Session, tenant_id: uuid.UUID, steps) -> set[uuid.UUID]:
    # The same for the steps a request sends. An unknown pipeline names none: the service
    # refuses it.
    used = {step.connection_id for step in steps if step.kind == _SQL}
    pipeline_ids = [step.pipeline_id for step in steps if step.kind == _PIPELINE]
    if pipeline_ids:
        for source, destination in db.execute(
            sa.select(Pipeline.source_config_id, Pipeline.destination_config_id).where(
                Pipeline.tenant_id == tenant_id, Pipeline.id.in_(pipeline_ids)
            )
        ):
            used.update((source, destination))
    return used


def writes_sql(db: Session, tenant_id: uuid.UUID, job_id: uuid.UUID | None, steps) -> bool:
    # Whether saving these steps puts SQL on a connection that the job doesn't already run there
    # (jobs:sql): a statement that is new or changed, moved to another connection, there once
    # more than before, or given more retries than its author gave it, each of which runs it
    # once more. Reordering steps, renaming one and lowering its retries are not. Read under the
    # job's lock (lock_job), so the steps compared are the ones the save replaces.
    stored: dict = {}
    if job_id is not None:
        for connection_id, statement, max_retries in db.execute(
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


def changes_parameters(db: Session, tenant_id: uuid.UUID, job_id: uuid.UUID | None, sent) -> bool:
    # Whether a save defines the job's parameters anew (jobs:sql): a default is what every
    # scheduled run sends, and a type how a step's database reads it. The list sent back as it is
    # stored changes nothing. Read under the job's lock, as writes_sql.
    stored: list = []
    if job_id is not None:
        row = db.get(Job, job_id)
        stored = (row.parameters or []) if row is not None and row.tenant_id == tenant_id else []
    return _stored_parameters(sent) != stored


def _stored_parameters(sent) -> list[dict]:
    return [{"name": p.name, "type": p.type.value, "default": p.default} for p in sent]


def _check_parameters(steps: list[dict], stored: list | None, status_code: int = 400) -> None:
    # Every parameter a SQL step names is one it can have: checked on a save, and again when a
    # run is asked for, since a pipeline renamed since is a step of another name.
    try:
        parameters.check(steps, parameters.definitions(stored))
    except parameters.ParameterProblem as exc:
        raise HTTPException(status_code=status_code, detail=str(exc))


def _as_kept(steps, pipelines: dict) -> list[dict]:
    # The steps a request sends in the shape a job run keeps them (jobs.snapshot), as far as a
    # parameter's check reads them.
    return [
        {"kind": _PIPELINE, "pipeline_name": pipelines[step.pipeline_id].name, "with_previous": step.with_previous}
        if step.kind == _PIPELINE
        else {"kind": _SQL, "name": step.name, "statement": step.statement, "with_previous": step.with_previous}
        for step in steps
    ]


def _check_steps(
    db: Session, tenant_id: uuid.UUID, steps, job_id: uuid.UUID | None = None, defined: list | None = None
) -> None:
    if steps and steps[0].with_previous:
        raise HTTPException(status_code=400, detail="The first step has no step before it to run beside")
    pipeline_ids = [step.pipeline_id for step in steps if step.kind == _PIPELINE]
    if len(set(pipeline_ids)) != len(pipeline_ids):
        raise HTTPException(status_code=400, detail="A pipeline can be a step of a job only once")
    # Locked, in id order, and read again: a pipeline's edit holds the same lock while it checks
    # that it is no job's step, so a schedule of its own and a place in a job never both commit.
    pipelines = {
        p.id: p
        for p in db.scalars(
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
    taken = db.execute(
        sa.select(Pipeline.name, Job.name)
        .join(JobStep, JobStep.pipeline_id == Pipeline.id)
        .join(Job, Job.id == JobStep.job_id)
        .where(JobStep.pipeline_id.in_(pipeline_ids), JobStep.job_id != job_id if job_id is not None else sa.true())
    ).first()
    if taken is not None:
        raise HTTPException(status_code=409, detail=f"Pipeline '{taken[0]}' is already a step of the job '{taken[1]}'")
    registry = get_registry()
    # The places on a disabled connection the job's SQL steps already have: it holds the steps
    # there, and nothing more is put on it.
    had = Counter(
        db.scalars(sa.select(JobStep.connection_id).where(JobStep.job_id == job_id, JobStep.kind == JobStepKind.SQL))
        if job_id is not None
        else ()
    )
    for step in steps:
        if step.kind != _SQL:
            continue
        _check_retries(step.max_retries, step.retry_delay_seconds)
        connection = db.get(Connection, step.connection_id)
        if connection is None or connection.tenant_id != tenant_id:
            raise HTTPException(status_code=400, detail=f"Unknown connection: {step.connection_id}")
        if "destination" not in connection.roles:
            raise HTTPException(
                status_code=400, detail=f"'{connection.name}' is not a destination: a SQL step runs on one"
            )
        had[connection.id] -= 1
        if connection.status == ConnectionStatus.DISABLED and had[connection.id] < 0:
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
    _check_parameters(_as_kept(steps, pipelines), defined)


def _write_steps(db: Session, job_id: uuid.UUID, steps) -> None:
    db.execute(sa.delete(JobStep).where(JobStep.job_id == job_id))
    for position, step in enumerate(steps):
        if step.kind == _PIPELINE:
            db.add(
                JobStep(
                    job_id=job_id,
                    position=position,
                    kind=JobStepKind.PIPELINE,
                    pipeline_id=step.pipeline_id,
                    with_previous=step.with_previous,
                )
            )
        else:
            db.add(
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


def _commit(db: Session) -> None:
    # The two unique indexes decide, whatever the checks above read: a name taken, or a pipeline
    # another job took since.
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if "uix_job_step_pipeline" in str(exc.orig) or "job_steps.pipeline_id" in str(exc.orig):
            raise HTTPException(status_code=409, detail="One of these pipelines is already a step of another job")
        raise HTTPException(status_code=409, detail="A job with this name already exists")


def create_job(db: Session, actor: Principal, payload: JobCreate) -> dict:
    schedule_type = _schedule_type(payload.schedule_type)
    _check_schedule_config(schedule_type, payload.schedule_config)
    defined = _stored_parameters(payload.parameters)
    _check_steps(db, actor.tenant_id, payload.steps, defined=defined)
    row = Job(
        tenant_id=actor.tenant_id,
        name=payload.name,
        description=payload.description,
        schedule_type=schedule_type,
        schedule_config=payload.schedule_config,
        status=JobStatus.ACTIVE,
        parameters=defined or None,
    )
    db.add(row)
    with conflict(db, "A job with this name already exists"):
        db.flush()
    _write_steps(db, row.id, payload.steps)
    _commit(db)
    return get_job(db, actor, row.id)


def update_job(db: Session, actor: Principal, job_id: uuid.UUID, payload: JobUpdate) -> dict:
    # A run under way keeps the steps it was queued with: an edit changes the next one.
    row = _job(db, actor.tenant_id, job_id, lock=True)
    patch = payload.model_dump(exclude_unset=True)
    schedule_type = _schedule_type(patch["schedule_type"]) if "schedule_type" in patch else row.schedule_type
    schedule_config = patch.get("schedule_config", row.schedule_config)
    _check_schedule_config(schedule_type, schedule_config, row.schedule_config)
    defined = _stored_parameters(payload.parameters) if payload.parameters is not None else row.parameters
    if "steps" in patch:
        _check_steps(db, actor.tenant_id, payload.steps, job_id=row.id, defined=defined)
        _write_steps(db, row.id, payload.steps)
    elif "parameters" in patch:
        # The steps stay: a parameter one of them names can't be taken away under it.
        _check_parameters(jobs.snapshot(db, row.id), defined)
    row.parameters = defined or None
    if schedule_type == ScheduleType.TIME_OF_DAY and (
        row.schedule_type != schedule_type or not same_schedule(schedule_config, row.schedule_config)
    ):
        # As a pipeline's: only set times from here on are run.
        row.schedule_since = database_now(db)
    row.schedule_type = schedule_type
    row.schedule_config = schedule_config
    if "name" in patch:
        row.name = patch["name"]
    if "description" in patch:
        row.description = patch["description"]
    _commit(db)
    return get_job(db, actor, row.id)


_ACTIVE, _PAUSED = JobStatus.ACTIVE, JobStatus.PAUSED
# As a pipeline's: repeating an action is not an error.
_TRANSITIONS = {"pause": _PAUSED, "resume": _ACTIVE}


def set_status(db: Session, actor: Principal, job_id: uuid.UUID, action: str) -> dict:
    # A pause stops the schedule. A run under way carries on, and Run now still works, as for a
    # paused pipeline.
    row = _job(db, actor.tenant_id, job_id, lock=True)
    row.status = _TRANSITIONS[action]
    db.commit()
    return get_job(db, actor, row.id)


def delete_job(db: Session, tenant_id: uuid.UUID, job_id: uuid.UUID) -> None:
    row = _job(db, tenant_id, job_id, lock=True)
    running = db.scalar(sa.select(JobRun.id).where(JobRun.job_id == row.id, JobRun.status == JobRunStatus.RUNNING))
    if running is not None:
        raise HTTPException(status_code=409, detail="Cannot delete a job while a run of it is in progress")
    # Children are removed explicitly: no foreign key here has an ON DELETE CASCADE. Its
    # pipelines, and the runs they made as its steps, stay.
    runs = sa.select(JobRun.id).where(JobRun.job_id == row.id)
    db.execute(
        sa.update(PipelineRun)
        .where(PipelineRun.job_run_id.in_(runs))
        .values(job_run_id=None, job_deleted=True)
        .execution_options(synchronize_session=False)
    )
    db.execute(sa.delete(SqlStepRun).where(SqlStepRun.job_run_id.in_(runs)))
    db.execute(sa.delete(JobRun).where(JobRun.job_id == row.id))
    db.execute(sa.delete(JobStep).where(JobStep.job_id == row.id))
    db.delete(row)
    db.commit()


def _attempts(db: Session, runs: Sequence[JobRun]) -> tuple[dict, dict, dict]:
    # Every attempt at every step of a page of job runs, in two queries: a pipeline step's by
    # (job run, pipeline), a SQL step's by (job run, position). And each pipeline step's latest
    # run itself, which is what its job run reads to decide what the step is owed (jobs.owed).
    ids = [run.id for run in runs]
    by_pipeline: dict = {}
    by_position: dict = {}
    latest: dict = {}
    if not ids:
        return by_pipeline, by_position, latest
    for r in db.scalars(
        sa.select(PipelineRun).where(PipelineRun.job_run_id.in_(ids)).order_by(PipelineRun.queued_at, PipelineRun.id)
    ):
        latest[(r.job_run_id, str(r.pipeline_id))] = r
        by_pipeline.setdefault((r.job_run_id, str(r.pipeline_id)), []).append(
            {
                "run_id": str(r.id),
                "attempt": r.attempt,
                "status": r.status.value,
                "scheduled_for": iso(r.scheduled_for),
                "queued_at": iso(r.queued_at),
                "started_at": iso(r.started_at),
                "completed_at": iso(r.completed_at),
                # Its first line: the whole of it is on the run's own page.
                "error_message": alerts.headline(r.error_message) if r.error_message else None,
                "rows_affected": None,
                "rows_read": r.records_extracted,
                "rows_written": r.records_written,
            }
        )
    for s in db.scalars(
        sa.select(SqlStepRun).where(SqlStepRun.job_run_id.in_(ids)).order_by(SqlStepRun.position, SqlStepRun.attempt)
    ):
        by_position.setdefault((s.job_run_id, s.position), []).append(
            {
                "run_id": None,
                "attempt": s.attempt,
                "status": s.status.value,
                "scheduled_for": iso(s.scheduled_for),
                "queued_at": iso(s.queued_at),
                "started_at": iso(s.started_at),
                "completed_at": iso(s.completed_at),
                "error_message": s.error_message,
                "rows_affected": s.rows_affected,
                "parameters": _values(s.parameters),
            }
        )
    return by_pipeline, by_position, latest


def _waits(
    db: Session, tenant_id: uuid.UUID, runs: Sequence[JobRun], latest
) -> tuple[Callable[[JobRun, dict, list[dict]], str | None], dict]:
    # Why a step of a job run still going has not started, when that is something only a person
    # ends: its pipeline paused, or a connection it acts through paused or disabled. Two queries
    # for a page of runs, none when no run is going. With it, those runs' pipelines.
    going = [run for run in runs if run.status == JobRunStatus.RUNNING]
    pipelines: dict = {}
    connections: dict = {}
    if going:
        ids = {uuid.UUID(s["pipeline_id"]) for run in going for s in run.steps if s["kind"] == _PIPELINE}
        if ids:
            for p in db.scalars(sa.select(Pipeline).where(Pipeline.tenant_id == tenant_id, Pipeline.id.in_(ids))):
                pipelines[str(p.id)] = p
        used = {uuid.UUID(s["connection_id"]) for run in going for s in run.steps if s["kind"] == _SQL}
        for p in pipelines.values():
            used.update((p.source_config_id, p.destination_config_id))
        if used:
            for c in db.scalars(
                sa.select(Connection).where(Connection.id.in_(used), Connection.status != ConnectionStatus.ACTIVE)
            ):
                connections[c.id] = f"Connection {c.name} is {c.status.value.lower()}"

    def waits(run: JobRun, step, attempts) -> str | None:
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


def _step_status(run: JobRun, index: int, attempts: list[dict]) -> str:
    # Not this run's: before the step a person had it start from, or done in the run it retries.
    if index < run.start_position or index in (run.skipped or ()):
        return "SKIPPED"
    # A step of the group the run ended on is as the run recorded it (ended_steps): retention can
    # keep an earlier attempt of a capped step for its checkpoint and purge the one that failed.
    if run.ended_steps and str(index) in run.ended_steps:
        return run.ended_steps[str(index)]
    if attempts:
        return attempts[-1]["status"]
    # It has none: they were purged with the pipeline's old runs (retention.purge_runs), or it
    # never started. The job run's own row says how it went: past it, or, with no record (a
    # person's cancel, a run from before the record), how the run ended.
    if index < run.position:
        return "SUCCEEDED"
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


def _retry_problem(db: Session, run: JobRun, latest: dict | None = None) -> str | None:
    # Why a run can't be retried from the step it stopped at; None when it can. Only a job's
    # latest run: after a newer one, the steps before the failed one are no longer the load the
    # rest would follow. `latest`: its job's latest run, when the caller has read it already.
    if run.status not in _RETRIED:
        return "Only a job run that failed or was canceled can be retried"
    newest = (latest if latest is not None else _latest_runs(db, [run.job_id])).get(run.job_id)
    if newest is None or newest.id != run.id:
        return "The job has run since. Run it from a step instead."
    steps = jobs.snapshot(db, run.job_id)
    if not _same_shape(run.steps, steps):
        return "The job's steps have changed since this run. Run it from a step instead."
    # What its SQL steps name must still be there to give (#582): the same checks as a run asked
    # for from a step, so a run said to be retryable is one a retry takes.
    job = db.get(Job, run.job_id)
    try:
        parameters.check(steps, parameters.definitions(job.parameters if job is not None else None))
    except parameters.ParameterProblem as exc:
        return str(exc)
    skipped, outputs = _taken_over(db, run)
    return _skipped_source(steps, run.position, skipped, outputs)


def _taken_over(db: Session, run: JobRun) -> tuple[set[int], dict]:
    # What a retry takes from the run it retries: the steps it leaves out, and what they and the
    # steps before them produced there.
    skipped = _finished_beside(db, run.tenant_id, run)
    outputs = {
        index: produced
        for index, produced in (run.outputs or {}).items()
        if int(index) < run.position or int(index) in skipped
    }
    return skipped, outputs


def _run_places(db: Session, tenant_id: uuid.UUID, runs: Sequence[JobRun]) -> dict:
    # Where the pipeline steps of a page of runs read and write, as their pipelines stand now: a
    # pipeline's route never changes, and one since deleted has none.
    ids = {uuid.UUID(s["pipeline_id"]) for run in runs for s in run.steps if s["kind"] == _PIPELINE}
    if not ids:
        return {}
    pipelines = db.scalars(sa.select(Pipeline).where(Pipeline.tenant_id == tenant_id, Pipeline.id.in_(ids))).all()
    return {str(pipeline_id): place for pipeline_id, place in _places(db, pipelines).items()}


def _retryable(db: Session, runs: Sequence[JobRun]) -> set[uuid.UUID]:
    # One read of each job's latest run for the page: only that run can be retried.
    ended = [run for run in runs if run.status in _RETRIED]
    if not ended:
        return set()
    latest = _latest_runs(db, list({run.job_id for run in ended}))
    return {run.id for run in ended if _retry_problem(db, run, latest) is None}


def _values(held: dict | None) -> list[dict] | None:
    if held is None:
        return None
    return [{"name": name, "type": value["type"], "value": value["value"]} for name, value in held.items()]


def _serialize_runs(db: Session, actor: Principal, runs: Sequence[JobRun]) -> list[dict]:
    # usable: whether the caller may use every connection the run acts through, by the steps it
    # was queued with, which is what canceling it asks (connections_of_run).
    through = _runs_act_through(db, actor.tenant_id, runs)
    usable = usable_connections(db, actor, set().union(*through.values()))
    names = dict(db.execute(sa.select(Job.id, Job.name).where(Job.id.in_({run.job_id for run in runs}))).tuples().all())
    by_pipeline, by_position, latest = _attempts(db, runs)
    waits, pipelines = _waits(db, actor.tenant_id, runs, latest)
    retryable = _retryable(db, runs)
    places = _run_places(db, actor.tenant_id, runs)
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
                "scheduled_for": iso(run.scheduled_for),
                "queued_at": iso(run.queued_at),
                "completed_at": iso(run.completed_at),
                "error_message": run.error_message,
                "usable": all(usable.get(str(c), True) for c in through[run.id]),
                "waiting_since": iso(run.waiting_since) if run.status == JobRunStatus.RUNNING else None,
                "parameters": _values(run.parameters) or [],
                "steps": steps,
            }
        )
    return out


def list_runs(db: Session, actor: Principal, job_id: uuid.UUID, limit: int = DEFAULT_LIMIT, offset: int = 0) -> dict:
    _job(db, actor.tenant_id, job_id)
    limit, offset = page(limit, offset)
    total = db.scalar(sa.select(sa.func.count()).select_from(JobRun).where(JobRun.job_id == job_id))
    runs = db.scalars(
        sa.select(JobRun).where(JobRun.job_id == job_id).order_by(*newest_first(JobRun)).limit(limit).offset(offset)
    ).all()
    return {"items": _serialize_runs(db, actor, runs), "total": total or 0}


def _run(db: Session, tenant_id: uuid.UUID, run_id: uuid.UUID) -> JobRun:
    return get_in_tenant(db, JobRun, run_id, tenant_id, "Job run", afresh=True)


def get_run(db: Session, actor: Principal, run_id: uuid.UUID) -> dict:
    return _serialize_runs(db, actor, [_run(db, actor.tenant_id, run_id)])[0]


def _start(db: Session, job: Job, **how) -> uuid.UUID:
    # Nor while a connection one of its steps acts through is paused or disabled, as a pipeline's
    # Run now (#484): the run would only wait at that step. Only the friendly answer: a pause
    # that commits after this read finds a run that waits there.
    holder = job_holders(db, [job.id]).get(job.id)
    if holder is not None:
        db.rollback()
        raise HTTPException(status_code=409, detail=held_reason(holder))
    # The read first is more than the friendly answer: an insert beside a run the scheduler is
    # ending would wait on that run's row while holding the job's, and the scheduler, holding the
    # run's, waits on the job's to record its alert (jobs._alert). A read waits on nothing.
    going = db.scalar(sa.select(JobRun.id).where(JobRun.job_id == job.id, JobRun.status == JobRunStatus.RUNNING))
    run_id = None if going is not None else jobs.queue_run(db, job, **how)
    if run_id is None:
        db.rollback()
        raise HTTPException(status_code=409, detail="A run of this job is already in progress")
    db.commit()
    # Its first step now, not on the scheduler's next tick. A failure here is the scheduler's to
    # try again: the run is queued.
    try:
        jobs.advance(db, run_id)
        db.commit()
    except Exception:
        log.exception("Job run %s: could not start its first step", run_id)
        db.rollback()
    return run_id


def _skipped_source(steps: list[dict], start: int, skipped: set[int], outputs: dict) -> str | None:
    # Why a run that begins at `start` and leaves out `skipped` can't run: a SQL step it would run
    # names a value of a step it would not, which has none to give (`outputs`: what a retry takes
    # over from the run it retries). None when every value has a step to come from.
    for index in range(start, len(steps)):
        if index in skipped or steps[index]["kind"] != _SQL:
            continue
        for key, source in parameters.sources(steps, index).items():
            if (source < start or source in skipped) and str(source) not in outputs:
                return (
                    f"Step {index + 1} ({parameters.step_label(steps[index])}) uses {{{{ {key} }}}}, a value of "
                    f"step {source + 1} ({parameters.step_label(steps[source])}), which this run would not run. "
                    f"Start at step {source + 1} or before it."
                )
    return None


def _run_values(row: Job, given: dict | None) -> dict | None:
    try:
        return parameters.for_run(row.parameters, given)
    except parameters.ParameterProblem as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def trigger_run(
    db: Session, actor: Principal, job_id: uuid.UUID, from_step: int | None = None, given: dict | None = None
) -> dict:
    # Locked so two requests serialize; the one-running-run index is what holds against the
    # scheduler. A paused job still runs when asked, as a paused pipeline does.
    # from_step, from 1: the run begins there and the steps before it are not its own. Only a
    # step that starts a group: one beside another has no start of its own.
    row = _job(db, actor.tenant_id, job_id, lock=True)
    start = 0
    steps = jobs.snapshot(db, row.id)
    values = _run_values(row, given)
    _check_parameters(steps, row.parameters, status_code=409)
    if from_step is not None:
        start = from_step - 1
        if start >= len(steps):
            raise HTTPException(status_code=400, detail=f"The job has no step {from_step}")
        if steps[start]["with_previous"]:
            raise HTTPException(
                status_code=400,
                detail=f"Step {from_step} runs beside the step before it. Start from the first of them.",
            )
        # The steps before it produce nothing in this run, so nothing after may name their values.
        problem = _skipped_source(steps, start, set(), {})
        if problem is not None:
            raise HTTPException(status_code=409, detail=problem)
    return get_run(db, actor, _start(db, row, start=start, parameters=values))


def job_of_run(db: Session, tenant_id: uuid.UUID, run_id: uuid.UUID) -> uuid.UUID:
    return _run(db, tenant_id, run_id).job_id


def retry_run(db: Session, actor: Principal, run_id: uuid.UUID) -> dict:
    # A new run of the job as it is now, from the step this one stopped at, leaving out the steps
    # beside it that had finished. Under the job's lock, which an edit of its steps takes too.
    run = _run(db, actor.tenant_id, run_id)
    row = _job(db, actor.tenant_id, run.job_id, lock=True)
    run = _run(db, actor.tenant_id, run_id)
    problem = _retry_problem(db, run)
    if problem is not None:
        raise HTTPException(status_code=409, detail=problem)
    # The retry has the values the run it retries had (#582): what the steps it leaves out
    # produced there, and each parameter the job still defines with that type, at that run's value.
    skipped, outputs = _taken_over(db, run)
    defined = parameters.definitions(row.parameters)
    had = {
        name: value["value"]
        for name, value in (run.parameters or {}).items()
        if name in defined and defined[name].value == value["type"]
    }
    return get_run(
        db,
        actor,
        _start(
            db,
            row,
            start=run.position,
            skipped=skipped,
            retry_of=run.id,
            parameters=_run_values(row, had),
            outputs=outputs,
        ),
    )


def _finished_beside(db: Session, tenant_id: uuid.UUID, run: JobRun) -> set[int]:
    # The steps of the group a run stopped at that a retry leaves out: those it had already left
    # out, and those whose last attempt succeeded with nothing more owed (a capped read that
    # stopped at its cap is run again, and carries on from its checkpoint). A step whose attempts
    # are gone is run again.
    _, by_position, latest = _attempts(db, [run])
    done = set()
    for index in jobs.group_at(run.steps, run.position):
        step = run.steps[index]
        if index in (run.skipped or ()):
            done.add(index)
        elif step["kind"] == _PIPELINE:
            last = latest.get((run.id, step["pipeline_id"]))
            pipeline = db.get(Pipeline, uuid.UUID(step["pipeline_id"]))
            if last is not None and last.status == RunStatus.SUCCEEDED:
                if pipeline is None or pipeline.tenant_id != tenant_id or jobs.owed(pipeline, last) is None:
                    done.add(index)
        else:
            attempts = by_position.get((run.id, index), [])
            if attempts and attempts[-1]["status"] == RunStatus.SUCCEEDED.value:
                done.add(index)
    return done


def cancel_run(db: Session, actor: Principal, run_id: uuid.UUID) -> dict:
    _run(db, actor.tenant_id, run_id)
    if not jobs.cancel_run(db, run_id, f"Canceled by {actor.label}", Settings().stale_claim_threshold_seconds):
        db.rollback()
        raise HTTPException(status_code=409, detail="The job run has already finished")
    db.commit()
    return get_run(db, actor, run_id)
