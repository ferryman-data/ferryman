import statistics
import uuid
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.orm import Session

from ferryman.config import Settings
from ferryman.db.models.alert import AlertDelivery
from ferryman.db.models.job import Job, JobRun, SqlStepRun
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.process import Process
from ferryman.db.session import database_now
from ferryman.enums import HELD_RUN_STATUSES, ProcessRole, RunStatus
from ferryman.run_limits import may_start, waiting_since
from ferryman.utc import aware, iso
from ferryman.worker.sql_steps import _held as sql_step_is_held

# A process is shown as not responding once it has missed this many heartbeats in a row, and never
# later than the stale-claim threshold, which decides when a run is taken from its worker: saying
# so on a page costs nothing, taking a run back does, and a worker whose run was taken back must
# not still read as running.
MISSED_BEATS = 3


def silent_after_seconds(settings: Settings) -> int:
    return min(MISSED_BEATS * settings.worker_heartbeat_seconds, settings.stale_claim_threshold_seconds)


def _last_tick_at(process: Process, state: dict) -> str | None:
    # The scheduler says how long before its beat the tick ended; the beat's time is the
    # database's, so the answer's times are all one clock's.
    ago = state.get("last_tick_ago_seconds")
    if not isinstance(ago, int | float):
        return None
    return iso(aware(process.last_seen_at) - timedelta(seconds=ago))


# A run a worker holds, with who holds it: the claiming process's row when the claim kept one, and
# the worker's name.
Held = tuple[uuid.UUID | None, str, dict]


def _pipeline_work(db: Session, tenant_id: uuid.UUID, workers: list[str]) -> list[Held]:
    work: list[Held] = []
    if not workers:
        return work
    rows = db.execute(
        sa.select(PipelineRun, Pipeline.name)
        .join(Pipeline, Pipeline.id == PipelineRun.pipeline_id)
        .where(
            PipelineRun.tenant_id == tenant_id,
            PipelineRun.status.in_(list(HELD_RUN_STATUSES)),
            PipelineRun.worker_id.in_(workers),
        )
        .order_by(PipelineRun.queued_at.asc())
    )
    for run, name in rows:
        work.append(
            (
                run.process_id,
                run.worker_id,
                {
                    "kind": "pipeline",
                    "run_id": str(run.id),
                    "status": run.status.value,
                    "since": iso(aware(run.started_at)),
                    "pipeline_id": str(run.pipeline_id),
                    "pipeline_name": name,
                    "job_id": None,
                    "job_name": None,
                    "job_run_id": str(run.job_run_id) if run.job_run_id else None,
                    "step_name": None,
                },
            )
        )
    return work


def _sql_work(db: Session, tenant_id: uuid.UUID, workers: list[str]) -> list[Held]:
    work: list[Held] = []
    if not workers:
        return work
    rows = db.execute(
        sa.select(SqlStepRun, JobRun.steps, Job.id, Job.name)
        .join(JobRun, JobRun.id == SqlStepRun.job_run_id)
        .join(Job, Job.id == JobRun.job_id)
        .where(
            SqlStepRun.tenant_id == tenant_id,
            SqlStepRun.status == RunStatus.RUNNING,
            SqlStepRun.worker_id.in_(workers),
        )
        .order_by(SqlStepRun.queued_at.asc())
    )
    for run, steps, job_id, job_name in rows:
        step = steps[run.position] if steps and run.position < len(steps) else {}
        work.append(
            (
                run.process_id,
                run.worker_id,
                {
                    "kind": "sql_step",
                    "run_id": str(run.id),
                    "status": run.status.value,
                    "since": iso(aware(run.started_at)),
                    "pipeline_id": None,
                    "pipeline_name": None,
                    "job_id": str(job_id),
                    "job_name": job_name,
                    "job_run_id": str(run.job_run_id),
                    "step_name": step.get("name"),
                },
            )
        )
    return work


def _queue(db: Session, tenant_id: uuid.UUID, now: datetime) -> dict:
    # What a worker could claim now, by the workers' own filters: a retry waiting out its backoff
    # and a run its connection holds back are queued but not waiting on a worker.
    due = sa.or_(PipelineRun.scheduled_for.is_(None), PipelineRun.scheduled_for <= now)
    waiting, oldest = db.execute(
        sa.select(sa.func.count(), sa.func.min(waiting_since(PipelineRun))).where(
            PipelineRun.tenant_id == tenant_id, PipelineRun.status == RunStatus.QUEUED, due, may_start(now)
        )
    ).one()
    running = db.scalar(
        sa.select(sa.func.count()).where(
            PipelineRun.tenant_id == tenant_id, PipelineRun.status.in_(list(HELD_RUN_STATUSES))
        )
    )
    sql_due = sa.or_(SqlStepRun.scheduled_for.is_(None), SqlStepRun.scheduled_for <= now)
    sql_waiting, sql_oldest = db.execute(
        sa.select(sa.func.count(), sa.func.min(waiting_since(SqlStepRun))).where(
            SqlStepRun.tenant_id == tenant_id, SqlStepRun.status == RunStatus.QUEUED, sql_due, ~sql_step_is_held()
        )
    ).one()
    sql_running = db.scalar(
        sa.select(sa.func.count()).where(SqlStepRun.tenant_id == tenant_id, SqlStepRun.status == RunStatus.RUNNING)
    )
    pending, oldest_alert = db.execute(
        sa.select(sa.func.count(), sa.func.min(AlertDelivery.created_at)).where(
            AlertDelivery.tenant_id == tenant_id, AlertDelivery.status == "pending"
        )
    ).one()
    return {
        "waiting": waiting,
        "oldest_waiting_since": iso(min((aware(at) for at in (oldest, sql_oldest) if at is not None), default=None)),
        "running": running or 0,
        "sql_steps_waiting": sql_waiting or 0,
        "sql_steps_running": sql_running or 0,
        "alerts_pending": pending,
        "oldest_pending_alert_since": iso(aware(oldest_alert)),
    }


def _holders(processes: list[Process], cutoff: datetime) -> set[uuid.UUID]:
    # For a run whose claim names no row here (made before claims kept one, or by a worker whose
    # row is gone): it names its worker by `worker_id`, which a restarted worker keeps and two
    # workers on one host share, so a name can have several rows. Its work is shown on the rows
    # that respond, or with none on the row seen last: never on the row a restart left behind
    # beside its successor.
    by_name: dict[str, list[Process]] = {}
    for process in processes:
        if process.role == ProcessRole.WORKER:
            by_name.setdefault(process.name, []).append(process)
    holders: set[uuid.UUID] = set()
    for rows in by_name.values():
        live = [p for p in rows if aware(p.last_seen_at) >= cutoff]
        holders.update(p.id for p in live or [max(rows, key=lambda p: aware(p.last_seen_at))])
    return holders


def list_processes(db: Session, tenant_id: uuid.UUID) -> dict:
    # The processes are the deployment's and carry no tenant; what each worker holds and the queue
    # are the caller's organization's, read from its own runs.
    now = database_now(db)
    silent_after = silent_after_seconds(Settings())
    cutoff = now - timedelta(seconds=silent_after)
    found = db.scalars(sa.select(Process).order_by(Process.role.asc(), Process.name.asc(), Process.started_at.asc()))
    processes = list(found)
    workers = sorted({p.name for p in processes if p.role == ProcessRole.WORKER})
    holders = _holders(processes, cutoff)
    # A run is its claiming process's, which two workers under one name don't share; only one
    # whose claim names no row listed here falls back to the name.
    rows = {p.id for p in processes}
    by_process: dict[uuid.UUID, list[dict]] = {}
    by_name: dict[str, list[dict]] = {}
    for process_id, name, item in _pipeline_work(db, tenant_id, workers) + _sql_work(db, tenant_id, workers):
        if process_id is not None and process_id in rows:
            by_process.setdefault(process_id, []).append(item)
        else:
            by_name.setdefault(name, []).append(item)
    out = []
    for process in processes:
        is_worker = process.role == ProcessRole.WORKER
        state = process.state or {}
        out.append(
            {
                "id": str(process.id),
                "role": process.role.value,
                "name": process.name,
                "version": process.version,
                "started_at": iso(aware(process.started_at)),
                "last_seen_at": iso(aware(process.last_seen_at)),
                "responding": aware(process.last_seen_at) >= cutoff,
                "memory_bytes": state.get("memory_bytes"),
                "cpu_percent": state.get("cpu_percent"),
                "last_tick_at": None if is_worker else _last_tick_at(process, state),
                "tick_seconds": None if is_worker else state.get("tick_seconds"),
                "tick_errors": None if is_worker else state.get("tick_errors"),
                "work": by_process.get(process.id, [])
                + (by_name.get(process.name, []) if process.id in holders else []),
            }
        )
    return {
        "checked_at": iso(now),
        "silent_after_seconds": silent_after,
        "processes": out,
        "queue": _queue(db, tenant_id, now),
    }


QUEUE_WAIT_HOURS = 24
# A run taken in the window was queued at most this long before it: what bounds the read to
# the runs the listing index holds for those days.
_QUEUED_WITHIN = timedelta(days=7)


def queue_wait(db: Session, tenant_id: uuid.UUID) -> dict:
    # How long the organization's pipeline runs waited for a worker, by the hour one took them: from
    # when a run could first be claimed (queued, or due when it was queued ahead of its time, as a
    # retry is) to its claim. Never to started_at, which a run writes only once it has connected
    # and prepared the destination's table; a run from before claims were kept has nothing else.
    # Time a connection's pause or limit held a run back is in the wait: a finished run no longer
    # says what it waited on.
    now = database_now(db)
    first = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=QUEUE_WAIT_HOURS - 1)
    taken = sa.func.coalesce(PipelineRun.claimed_at, PipelineRun.started_at)
    found = db.execute(
        sa.select(PipelineRun.queued_at, PipelineRun.scheduled_for, taken).where(
            PipelineRun.tenant_id == tenant_id,
            PipelineRun.queued_at >= first - _QUEUED_WITHIN,
            taken >= first,
        )
    )
    waits: list[list[float]] = [[] for _ in range(QUEUE_WAIT_HOURS)]
    for queued_at, scheduled_for, taken_at in found:
        started = aware(taken_at)
        due = max(aware(queued_at), aware(scheduled_for)) if scheduled_for is not None else aware(queued_at)
        hour = int((started - first).total_seconds() // 3600)
        if 0 <= hour < QUEUE_WAIT_HOURS:
            waits[hour].append(max(0.0, (started - due).total_seconds()))
    return {
        "checked_at": iso(now),
        "hours": [
            {
                "at": iso(first + timedelta(hours=hour)),
                "runs": len(seconds),
                "median_seconds": statistics.median(seconds) if seconds else None,
                "max_seconds": max(seconds) if seconds else None,
            }
            for hour, seconds in enumerate(waits)
        ],
    }
