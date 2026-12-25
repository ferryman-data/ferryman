import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, assert_never, cast

from fastapi import HTTPException
from sqlalchemy import DateTime, Integer, Uuid, delete, func, insert, literal, select, update
from sqlalchemy import cast as sql_cast
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.elements import ColumnElement

from ferryman import jobs
from ferryman.alerts import record_run_finished
from ferryman.api.lookup import conflict, get_in_tenant
from ferryman.api.paging import DEFAULT_LIMIT, page
from ferryman.api.pipelines import _pipeline
from ferryman.api.principal import Principal
from ferryman.api.queued import cancel_queued
from ferryman.config import Settings
from ferryman.connection_state import held_reason, holders, pipeline_is_held
from ferryman.connectors.registry import get_registry
from ferryman.db.models.connection import Connection
from ferryman.db.models.job import Job, JobRun
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.models.schema_change import SchemaChangeEvent
from ferryman.db.session import database_now, rows_changed
from ferryman.enums import ACTIVE_RUN_STATUSES, CancelCause, JobRunStatus, PipelineStatus, RunStatus
from ferryman.latest import newest_first
from ferryman.run_limits import held, hold, limited
from ferryman.utc import in_utc, iso


def _checkpoint_view(checkpoint: dict | None, connector: str | None) -> dict | None:
    # The checkpoint as runs show it. Its discovery is the source's (a Blob Storage folder's lists
    # the files of the last 10 minutes: about 1 MB in a busy folder, sent on every poll of a run
    # list), so the source says what of it to show; one no longer installed, or not named, shows
    # none of it rather than all.
    if not checkpoint or not isinstance(checkpoint.get("discovery"), dict):
        return checkpoint
    rest = {k: v for k, v in checkpoint.items() if k != "discovery"}
    if connector is None:
        return rest
    try:
        summary = get_registry().get_source(connector).discovery_summary(checkpoint["discovery"])
    except Exception:
        return rest
    return {**rest, "discovery": summary}


def _serialize(
    r, pipeline: Pipeline, retry=None, next_attempt_at=None, connector=None, waiting_on=None, job=None
) -> dict:
    return {
        "id": str(r.id),
        "pipeline_id": str(r.pipeline_id),
        "pipeline_name": pipeline.name,
        # The job run it is a step of (#213), and that job while it exists.
        "job_run_id": str(r.job_run_id) if r.job_run_id else None,
        "job": job,
        "status": r.status.value,
        "attempt": r.attempt,
        # None for a run past the pipeline's current limit: its retries were lowered since, and
        # "attempt 4 of 1" describes nothing.
        "max_attempts": pipeline.max_retries + 1 if r.attempt <= pipeline.max_retries + 1 else None,
        "retry": retry,
        "next_attempt_at": iso(next_attempt_at),
        "waiting_on": waiting_on,
        "scheduled_for": iso(r.scheduled_for),
        "worker_id": r.worker_id,
        "queued_at": iso(r.queued_at),
        "claimed_at": iso(r.claimed_at),
        "started_at": iso(r.started_at),
        "staged_at": iso(r.staged_at),
        "completed_at": iso(r.completed_at),
        "read_seconds": r.read_seconds,
        "stage_seconds": r.stage_seconds,
        "records_extracted": r.records_extracted,
        "records_written": r.records_written,
        "records_skipped": r.records_skipped,
        "records_inserted": r.records_inserted,
        "records_updated": r.records_updated,
        "records_deleted": r.records_deleted,
        "error_message": r.error_message,
        "checkpoint_data": _checkpoint_view(r.checkpoint_data, connector),
        "schema_changes": r.schema_changes,
        "source_stats": r.source_stats,
    }


def _retry_state(
    run: PipelineRun, pipeline: Pipeline, following, held: bool = False
) -> tuple[str | None, datetime | None]:
    # Mirrors the retry branch of scheduler.evaluator.upcoming_run: only the latest run of an ACTIVE pipeline is
    # retried, while attempt <= max_retries, and the retry is the very next run, at attempt + 1. A retry that
    # exists is told first: lowering max_retries leaves one already queued, or run, in place. And the
    # scheduler's pass, which queues none while a connection holds the pipeline (`held`, #484).
    if run.status != RunStatus.FAILED:
        return None, None
    if following is not None and following.attempt == run.attempt + 1:
        pending = following.status == RunStatus.QUEUED
        return "retried", following.scheduled_for if pending else None
    if run.attempt > pipeline.max_retries:
        return "exhausted", None
    if following is not None:
        return "superseded", None
    if pipeline.status != PipelineStatus.ACTIVE:
        return "inactive", None
    if held:
        return "held", None
    return "pending", None


def _following_runs(db: Session, runs: Sequence[PipelineRun]) -> dict:
    # The run right after each failed run, for the whole page in two queries: asked one run at
    # a time, a page of 200 runs made up to 200 more.
    failed = [r.id for r in runs if r.status == RunStatus.FAILED]
    if not failed:
        return {}
    later = aliased(PipelineRun)
    next_id = (
        select(later.id)
        .where(later.pipeline_id == PipelineRun.pipeline_id, later.queued_at > PipelineRun.queued_at)
        .order_by(later.queued_at, later.id)
        .limit(1)
        .correlate(PipelineRun)
        .scalar_subquery()
    )
    pairs = db.execute(select(PipelineRun.id, next_id).where(PipelineRun.id.in_(failed))).all()
    ids = {following for _, following in pairs if following is not None}
    loaded = {r.id: r for r in db.scalars(select(PipelineRun).where(PipelineRun.id.in_(ids)))} if ids else {}
    return {run_id: loaded.get(following) for run_id, following in pairs}


def _waiting(db: Session, runs: Sequence[PipelineRun], names: bool) -> dict:
    # What each queued run of the page waits on, by run id, and why (`reason`):
    # - `paused` or `disabled`: a connection of its pipeline is held (#484), due or not;
    # - `limit`: the first of its connections (the source's first) already holding its limit, only
    #   for a run a worker could otherwise take: a retry in its backoff waits on its time.
    # A held connection comes before a full one. The connection is named only for someone who may
    # see pipelines; the reason, and a limit, still say why it waits.
    queued = [r for r in runs if r.status == RunStatus.QUEUED]
    if not queued:
        return {}

    def on(connection, reason, limit: int | None = None) -> dict:
        return {
            "connection_id": str(connection.id) if names else None,
            "connection_name": connection.name if names else None,
            "limit": limit,
            "reason": reason,
        }

    holding_now = holders(db, {r.pipeline_id for r in queued})
    waiting = {
        r.id: on(holding_now[r.pipeline_id], holding_now[r.pipeline_id].status.value.lower())
        for r in queued
        if r.pipeline_id in holding_now
    }
    now = datetime.now(timezone.utc)
    due = [r for r in queued if r.id not in waiting and (r.scheduled_for is None or in_utc(r.scheduled_for) <= now)]
    connections = limited(db, {r.pipeline_id for r in due}) if due else {}
    if not connections:
        return waiting
    counts = held(db, {c.id for found in connections.values() for c in found})
    for r in due:
        full = next(
            (c for c in connections.get(r.pipeline_id, []) if counts[c.id] >= cast(int, c.max_concurrent_runs)), None
        )
        if full is not None:
            waiting[r.id] = on(full, "limit", full.max_concurrent_runs)
    return waiting


def _serialize_page(db: Session, runs: Sequence[PipelineRun], names: bool) -> list[dict]:
    pipelines = {p.id: p for p in db.scalars(select(Pipeline).where(Pipeline.id.in_({r.pipeline_id for r in runs})))}
    following = _following_runs(db, runs)
    connectors = dict(
        db.execute(
            select(Connection.id, Connection.connector).where(
                Connection.id.in_({p.source_config_id for p in pipelines.values()})
            )
        )
        .tuples()
        .all()
    )
    waiting = _waiting(db, runs, names)
    # The pipelines a connection holds, among those with a failed run on the page: their retry waits.
    failed = {r.pipeline_id for r in runs if r.status == RunStatus.FAILED}
    held_now = set(holders(db, failed)) if failed else set()
    job_runs = {r.job_run_id for r in runs if r.job_run_id}
    jobs: dict = {}
    # A job's step is retried by its job run alone (jobs._pipeline_step): once that has ended,
    # no retry is coming, whatever the pipeline's own rule would say.
    ended_job_runs = set()
    if job_runs:
        for job_run_id, status, job_id, name in db.execute(
            select(JobRun.id, JobRun.status, Job.id, Job.name)
            .join(Job, Job.id == JobRun.job_id)
            .where(JobRun.id.in_(job_runs))
        ):
            jobs[job_run_id] = {"id": str(job_id), "name": name}
            if status != JobRunStatus.RUNNING:
                ended_job_runs.add(job_run_id)
    return [
        _serialize(
            r,
            p,
            *(
                (None, None)
                if r.job_deleted or r.job_run_id in ended_job_runs
                else _retry_state(r, p, following.get(r.id), held=r.pipeline_id in held_now)
            ),
            connector=connectors.get(p.source_config_id),
            waiting_on=waiting.get(r.id),
            job=jobs.get(r.job_run_id),
        )
        for r in runs
        for p in (pipelines[r.pipeline_id],)
    ]


def _worked_seconds(db: Session) -> ColumnElement[Any]:
    # A run's time from its start to its end, as the pipeline page's charts count it. A run that
    # never started or ended has none, and no comparison takes it.
    if db.get_bind().dialect.name == "postgresql":
        return func.extract("epoch", PipelineRun.completed_at - PipelineRun.started_at)
    # SQLite's times are whole milliseconds, and two Julian days subtracted are a few hundred-
    # thousandths of a second out: rounded, a run of 5 s exactly is 5 s.
    days = func.julianday(PipelineRun.completed_at) - func.julianday(PipelineRun.started_at)
    return func.round(days * 86400.0, 3)


def list_runs(
    db: Session,
    tenant_id: uuid.UUID,
    pipeline_id: uuid.UUID | None = None,
    status: list[str] | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    queued_after: datetime | None = None,
    queued_before: datetime | None = None,
    names: bool = False,
    job_run_id=None,
    min_rows: int | None = None,
    min_seconds: int | None = None,
) -> dict:
    limit, offset = page(limit, offset)

    filters = [PipelineRun.tenant_id == tenant_id]
    if pipeline_id is not None:
        filters.append(PipelineRun.pipeline_id == pipeline_id)
    if job_run_id is not None:
        filters.append(PipelineRun.job_run_id == job_run_id)
    if status:
        known = {s.value for s in RunStatus}
        invalid = [s for s in status if s not in known]
        if invalid:
            raise HTTPException(status_code=400, detail=f"Invalid status: {', '.join(invalid)}")
        filters.append(PipelineRun.status.in_([RunStatus(s) for s in status]))
    # From queued_after up to, not including, queued_before: windows laid end to end miss no run
    # and count none twice.
    if queued_after is not None:
        filters.append(PipelineRun.queued_at >= in_utc(queued_after))
    if queued_before is not None:
        filters.append(PipelineRun.queued_at < in_utc(queued_before))
    if min_rows is not None:
        filters.append(PipelineRun.records_extracted >= min_rows)
    if min_seconds is not None:
        filters.append(_worked_seconds(db) >= min_seconds)

    # total is the size of the whole filtered set, so the pager can show "x-y of N".
    total = db.scalar(select(func.count()).select_from(PipelineRun).where(*filters))
    stmt = select(PipelineRun).where(*filters).order_by(*newest_first(PipelineRun)).limit(limit).offset(offset)
    return {"items": _serialize_page(db, db.scalars(stmt).all(), names), "total": total or 0}


def list_pipeline_runs(
    db: Session,
    tenant_id: uuid.UUID,
    pipeline_id: uuid.UUID,
    status: list[str] | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    queued_after: datetime | None = None,
    queued_before: datetime | None = None,
    names: bool = False,
    min_rows: int | None = None,
    min_seconds: int | None = None,
) -> dict:
    _pipeline(db, tenant_id, pipeline_id)
    return list_runs(
        db,
        tenant_id,
        pipeline_id=pipeline_id,
        status=status,
        limit=limit,
        offset=offset,
        queued_after=queued_after,
        queued_before=queued_before,
        names=names,
        min_rows=min_rows,
        min_seconds=min_seconds,
    )


def list_schema_changes(
    db: Session, tenant_id: uuid.UUID, pipeline_id: uuid.UUID, limit: int = DEFAULT_LIMIT, offset: int = 0
) -> dict:
    # What runs changed in the pipeline's destination table, newest first: one item a run, kept
    # after the run is deleted (run_id is then null).
    _pipeline(db, tenant_id, pipeline_id)
    limit, offset = page(limit, offset)
    scope = (SchemaChangeEvent.tenant_id == tenant_id, SchemaChangeEvent.pipeline_id == pipeline_id)
    total = db.scalar(select(func.count()).select_from(SchemaChangeEvent).where(*scope)) or 0
    events = db.scalars(
        select(SchemaChangeEvent)
        .where(*scope)
        .order_by(SchemaChangeEvent.changed_at.desc(), SchemaChangeEvent.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return {
        "items": [
            {
                "id": str(e.id),
                "changed_at": iso(e.changed_at),
                "run_id": str(e.run_id) if e.run_id else None,
                "changes": e.changes,
            }
            for e in events
        ],
        "total": total,
    }


def get_run(db: Session, tenant_id: uuid.UUID, run_id: uuid.UUID, names: bool = False) -> dict:
    # As a list shows it, retry state and checkpoint view included: a script that queued a run
    # reads it by the id it was given, where it had to page a list and search (#272).
    run = get_in_tenant(db, PipelineRun, run_id, tenant_id, "Run")
    return _serialize_page(db, [run], names)[0]


def _stats(db: Session, *scope) -> dict:
    # Successful runs only: a failed run's extract count is partial and its retry reads the same
    # rows again, and the change counts are only ever recorded on success.
    succeeded = (*scope, PipelineRun.status == RunStatus.SUCCEEDED)
    runs, read, inserted, updated, deleted = db.execute(
        select(
            func.count(),
            func.coalesce(func.sum(PipelineRun.records_extracted), 0),
            func.coalesce(func.sum(PipelineRun.records_inserted), 0),
            func.coalesce(func.sum(PipelineRun.records_updated), 0),
            func.coalesce(func.sum(PipelineRun.records_deleted), 0),
        ).where(*succeeded)
    ).one()
    # The oldest run counted: with retention, older runs are gone and the totals start here.
    since = db.scalar(select(func.min(PipelineRun.queued_at)).where(*succeeded))
    # Runs from before migration 0015 have no change counts; the SPA says where they start.
    counted_since = db.scalar(
        select(func.min(PipelineRun.queued_at)).where(*succeeded, PipelineRun.records_inserted.is_not(None))
    )
    return {
        "succeeded_runs": runs,
        "records_read": int(read),
        "records_inserted": int(inserted),
        "records_updated": int(updated),
        "records_deleted": int(deleted),
        "counted_since": iso(since),
        "changes_counted_since": iso(counted_since),
    }


def pipeline_stats(db: Session, tenant_id: uuid.UUID, pipeline_id: uuid.UUID) -> dict:
    _pipeline(db, tenant_id, pipeline_id)
    return _stats(db, PipelineRun.pipeline_id == pipeline_id)


def run_stats(db: Session, tenant_id: uuid.UUID) -> dict:
    return _stats(db, PipelineRun.tenant_id == tenant_id)


# The windows the Overview counts runs over: how many bars each is cut into, and a bar's seconds.
RUN_WINDOWS = {"1h": (12, 300), "4h": (16, 900), "24h": (24, 3600)}


def _outcome(status: RunStatus) -> str:
    match status:
        case RunStatus.SUCCEEDED:
            return "succeeded"
        case RunStatus.FAILED | RunStatus.CONFIG_ERROR:
            return "failed"
        case RunStatus.CANCELED:
            return "canceled"
        case RunStatus.QUEUED | RunStatus.CLAIMED | RunStatus.RUNNING | RunStatus.STAGED | RunStatus.MERGING:
            return "active"
        case _:
            assert_never(status)


def _queued_second(db: Session) -> ColumnElement[Any]:
    if db.get_bind().dialect.name == "postgresql":
        return func.floor(func.extract("epoch", PipelineRun.queued_at))
    # Whole seconds of the stored text: an older SQLite rounds 12:44:59.999999 up into 12:45.
    return sql_cast(func.strftime("%s", func.substr(PipelineRun.queued_at, 1, 19)), Integer)


def run_counts(db: Session, tenant_id: uuid.UUID, window: str) -> dict:
    # The organization's runs of the window by when each was queued, as the run lists place them
    # (`queued_after`), and by how each stands now: counted by the database, a row for each bar and
    # status, never by reading the runs. The bars are whole steps of the clock, the last one the
    # step still going, so the window begins at `since`, up to one bar short of its name: a list
    # asked from `since` holds exactly the runs counted.
    bars, seconds = RUN_WINDOWS[window]
    now = database_now(db)
    last = int(now.timestamp()) // seconds
    first = last - (bars - 1)
    since = datetime.fromtimestamp(first * seconds, timezone.utc)
    scope = (PipelineRun.tenant_id == tenant_id,)
    bar = func.floor(_queued_second(db) / seconds)
    counted = db.execute(
        select(bar, PipelineRun.status, func.count())
        .where(*scope, PipelineRun.queued_at >= since)
        .group_by(bar, PipelineRun.status)
    ).all()
    outcomes = ("succeeded", "failed", "canceled", "active")
    buckets = [dict.fromkeys(outcomes, 0) for _ in range(bars)]
    for at, status, runs in counted:
        # A run queued by a clock ahead of the database's counts in the bar still going.
        buckets[min(max(int(at) - first, 0), bars - 1)][_outcome(status)] += runs
    return {
        "checked_at": iso(now),
        "window": window,
        "since": iso(since),
        "bucket_seconds": seconds,
        # The newest run of any time: what an empty window says, and none before the first run.
        "latest_run_at": iso(db.scalar(select(func.max(PipelineRun.queued_at)).where(*scope))),
        **{outcome: sum(b[outcome] for b in buckets) for outcome in outcomes},
        "buckets": [{"at": iso(since + timedelta(seconds=n * seconds)), **bucket} for n, bucket in enumerate(buckets)],
    }


def trigger_run(db: Session, tenant_id: uuid.UUID, pipeline_id: uuid.UUID, names: bool = False) -> dict:
    # Row-lock the pipeline so two simultaneous triggers serialize: without it both
    # requests read "no active run" before either commits and both queue a run.
    # (No-op on SQLite, which the API tests use; real on Postgres.)
    pipeline = _pipeline(db, tenant_id, pipeline_id, lock=True)

    # Disabled is a hard stop: no schedule (the scheduler skips non-ACTIVE) and no
    # manual runs either. Paused deliberately still allows manual runs.
    if pipeline.status == PipelineStatus.DISABLED:
        raise HTTPException(status_code=409, detail="Pipeline is disabled")
    # Nor through a connection that is paused or disabled (#484): stricter than a paused
    # pipeline, which a person may still run. A run queued here would only wait.
    holder = holders(db, [pipeline_id]).get(pipeline_id)
    if holder is not None:
        raise HTTPException(status_code=409, detail=held_reason(holder))

    # A retry waiting out its backoff is replaced by the run asked for now (#126).
    # Not a job's (#213): its job run would queue the attempt again, and the pipeline would run
    # twice. The job is what runs this pipeline until that job run ends, also while a pause
    # holds the step with nothing queued: that attempt is queued when the pipeline is resumed.
    step = jobs.runs_pipeline(db, pipeline)
    if step is not None:
        job_name, paused = step
        detail = (
            f"The job '{job_name}' is waiting to run this pipeline, which is paused. "
            "Resume the pipeline, or cancel that job run to run the pipeline by hand."
            if paused
            else f"The job '{job_name}' is about to run this pipeline. Cancel that job run to run the pipeline by hand."
        )
        raise HTTPException(status_code=409, detail=detail)
    cancel_queued(db, [pipeline_id], "Canceled: replaced by Run now", cause=CancelCause.RUN_NOW, waiting_only=True)
    # Staging tables are keyed by pipeline, not run, so two concurrent runs of one
    # pipeline would corrupt each other. This check gives the friendly answer; the
    # one-active-run index is what makes it hold against the scheduler's insert.
    active = db.scalar(
        select(PipelineRun.id).where(
            PipelineRun.pipeline_id == pipeline_id,
            PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)),
        )
    )
    if active is not None:
        raise HTTPException(status_code=409, detail="A run is already in progress")

    # scheduled_for stays NULL: the worker claims null-scheduled runs immediately, and
    # NULL is excluded from the scheduler's partial unique dedup index.
    # The insert asks again whether a connection holds the pipeline, as the scheduler's does: the
    # pipeline's lock does not hold back a connection's pause, and one committed since the check
    # above would get this run queued in the hold.
    run_id = uuid.uuid4()
    columns = {
        "id": literal(run_id, type_=Uuid),
        "tenant_id": literal(tenant_id, type_=Uuid),
        "pipeline_id": Pipeline.id,
        "status": literal(RunStatus.QUEUED, type_=PipelineRun.status.type),
        "attempt": literal(1, type_=Integer),
        "queued_at": literal(database_now(db), type_=DateTime(timezone=True)),
    }
    with conflict(db, "A run is already in progress"):
        inserted = db.execute(
            insert(PipelineRun).from_select(
                list(columns),
                select(*columns.values()).where(Pipeline.id == pipeline_id, ~pipeline_is_held()),
                include_defaults=False,
            )
        )
        if rows_changed(inserted) != 1:
            # Nothing of this request is kept, the retry it canceled above included.
            db.rollback()
            holder = holders(db, [pipeline_id]).get(pipeline_id)
            detail = held_reason(holder) if holder is not None else "The pipeline's connection is paused or disabled"
            raise HTTPException(status_code=409, detail=detail)
        db.commit()
    run = cast(PipelineRun, db.get(PipelineRun, run_id))
    # As a list shows it: Run now on a connection at its limit says what the run waits on.
    return _serialize_page(db, [run], names)[0]


def cancel_run(db: Session, tenant_id: uuid.UUID, run_id: uuid.UUID, actor: Principal) -> dict:
    run = get_in_tenant(db, PipelineRun, run_id, tenant_id, "Run")
    # Revoking the claim token is what stops a worker that is executing the run: its next
    # fenced write (or heartbeat) no longer matches, so it stops without writing. Best
    # effort: a merge already in flight on the destination still commits.
    now = datetime.now(timezone.utc)
    canceled = db.execute(
        update(PipelineRun)
        .where(PipelineRun.id == run_id, PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)))
        .values(
            status=RunStatus.CANCELED,
            completed_at=now,
            # A worker holding it is only asked to stop, at its next heartbeat: until it has let
            # go (it clears this), or been silent as long as a worker may be, the run still
            # counts against its connections' limits (#478).
            **hold(now, Settings().stale_claim_threshold_seconds),
            error_message=f"Canceled by {actor.label}",
            claim_token=None,
            worker_id=None,
        )
        .execution_options(synchronize_session=False)
    )
    if rows_changed(canceled) != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="The run has already finished")
    db.execute(delete(RunClaim).where(RunClaim.run_id == run_id))
    record_run_finished(db, run_id)
    db.commit()
    db.refresh(run)
    return _serialize(run, cast(Pipeline, db.get(Pipeline, run.pipeline_id)))
