import functools
import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from prometheus_client import Counter, Gauge, Histogram
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import ObjectDeletedError

from ferryman import jobs
from ferryman.alerts import check_key_expiry, check_sla
from ferryman.connection_state import pipeline_is_held
from ferryman.db.models.alert import AlertDelivery
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.session import database_now, is_unique_violation, rows_changed
from ferryman.enums import ACTIVE_RUN_STATUSES, PipelineStatus, RunStatus
from ferryman.latest import latest
from ferryman.ops import Progress
from ferryman.processes import purge_silent
from ferryman.retention import PURGE_BATCH, purge_audit, purge_deliveries, purge_job_runs, purge_runs
from ferryman.run_limits import may_start, waiting_since
from ferryman.scheduler.evaluator import upcoming_run
from ferryman.utc import aware
from ferryman.worker.cleanup import reclaim_run
from ferryman.worker.signals import ShutdownFlag, sleep_unless_stopping

log = logging.getLogger(__name__)

TICK_SECONDS = Histogram(
    "ferryman_scheduler_tick_duration_seconds",
    "Time one scheduler tick took.",
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
TICK_ERRORS = Counter("ferryman_scheduler_tick_errors", "Scheduler ticks that raised.")
LAST_TICK = Gauge(
    "ferryman_scheduler_last_tick_timestamp_seconds",
    "When this scheduler last finished a tick without raising.",
)
RUNS_ENQUEUED = Counter(
    "ferryman_runs_enqueued",
    "Runs this scheduler queued: scheduled, a retry of a failed run, or the next part of a capped read.",
    ["kind"],
)
STALE_CLAIMS_RECLAIMED = Counter(
    "ferryman_stale_claims_reclaimed",
    "Runs whose worker stopped heartbeating, taken back by this scheduler.",
)
# Read from the database each tick, so every scheduler replica reports the same queue;
# aggregate them with max(), not sum().
RUNS_ACTIVE = Gauge(
    "ferryman_runs_active",
    "Runs in each active status across every tenant, as of this scheduler's last tick.",
    ["status"],
)
# Alerts not yet delivered, read from the outbox like the queue gauges: a count that only grows,
# or an oldest age past an hour, means alerts are not reaching anyone.
ALERTS_PENDING = Gauge(
    "ferryman_alerts_pending",
    "Alert deliveries waiting to be sent or retried, across every tenant.",
)
OLDEST_PENDING_ALERT_SECONDS = Gauge(
    "ferryman_oldest_pending_alert_age_seconds",
    "How long the oldest alert delivery still pending has waited; 0 when there is none.",
)
HISTORY_PURGED = Counter(
    "ferryman_history_purged",
    "Rows this scheduler deleted under the retention settings.",
    ["table"],
)
OLDEST_QUEUED_SECONDS = Gauge(
    "ferryman_oldest_queued_run_age_seconds",
    "How long the oldest run a worker could claim now has been queued; 0 when there is none.",
)


_REFUSALS_BEFORE_WARNING = 3


class SchedulerService:
    def __init__(
        self,
        session: Session,
        stale_claim_threshold_seconds: int = 600,
        run_retention_days: int = 0,
        audit_retention_days: int = 0,
        sweep_grace_seconds: float = 0,
        job_waiting_alert_seconds: int = 0,
    ) -> None:
        self._session = session
        self._stale_threshold = stale_claim_threshold_seconds
        self._job_waiting_alert = job_waiting_alert_seconds
        # How long this scheduler must have reached the database without a failed tick before
        # it reclaims a stale claim. While the database was away the workers' heartbeats
        # failed too: every claim is old when it comes back, and the first tick ran before
        # any worker's next beat. Long enough for one beat from each.
        self._sweep_grace = sweep_grace_seconds
        self._reaching_since: float | None = None
        self._last_good_start: float | None = None
        # How far apart run() spaces the ticks: a gap is only abnormal beyond it.
        self._interval: float = 0
        self._refused: dict = {}
        # Alert deliveries are kept as long as the runs they report.
        self._retention = {
            "pipeline_runs": run_retention_days,
            # After the pipeline runs that were their steps, which each names its job run.
            "job_runs": run_retention_days,
            "audit_events": audit_retention_days,
            "alert_deliveries": run_retention_days,
        }
        self._next_purge = {table: 0.0 for table in self._retention}
        self._next_sla_check = 0.0
        self._next_key_check = 0.0
        self._next_process_purge = 0.0
        # What this scheduler says of its loop in its row of `processes`, read from another thread.
        self._last_tick: float | None = None
        self._tick_seconds: float | None = None
        self._tick_errors = 0

    def state(self) -> dict:
        return {
            # How long ago, by a clock that only measures: the heartbeat that carries it is timed
            # by the database, and the page counts back from that, never from this host's clock.
            "last_tick_ago_seconds": None if self._last_tick is None else round(time.monotonic() - self._last_tick, 3),
            "tick_seconds": self._tick_seconds,
            "tick_errors": self._tick_errors,
        }

    def run(
        self,
        interval_seconds: int = 10,
        shutdown: ShutdownFlag | None = None,
        progress: Progress | None = None,
    ) -> None:
        self._interval = interval_seconds
        while not (shutdown is not None and shutdown.is_set()):
            if progress is not None:
                progress.beat()
            # One process schedules every tenant: an error must cost one tick, not the loop.
            began = time.monotonic()
            try:
                with TICK_SECONDS.time():
                    self.tick()
                LAST_TICK.set_to_current_time()
                self._last_tick = time.monotonic()
                self._tick_seconds = round(self._last_tick - began, 3)
            except Exception:
                TICK_ERRORS.inc()
                self._tick_errors += 1
                log.exception("Scheduler tick failed")
                self._session.rollback()
            try:
                self.observe_queue()
            except Exception:
                log.exception("Could not read the queue for metrics")
                self._session.rollback()
            self.check_slas()
            self.check_key_expiry()
            self.purge_history()
            self.purge_processes()
            self._session.expire_all()
            if shutdown is None:
                time.sleep(interval_seconds)
            else:
                sleep_unless_stopping(shutdown, interval_seconds)

    def tick(self) -> None:
        # The sweep first, so the pass reads each latest run as the sweep left it: a reclaimed run
        # is QUEUED again, or FAILED with no retry left, and the schedule takes over in this tick.
        now = time.monotonic()
        waits = self._sweep_grace > 0
        # The wait is counted from a tick that finished, never from one starting, and starts
        # again whenever this scheduler may have been blind for as long as the grace: the
        # time since the last good tick began is more than the interval and the grace
        # together. From its beginning, so a tick that itself sat blocked on the database
        # counts; past the interval, so ticks spaced wider than the grace still sweep.
        if waits and (
            self._last_good_start is None or now - self._last_good_start > self._interval + self._sweep_grace
        ):
            self._reaching_since = None
        try:
            if not waits or (self._reaching_since is not None and now - self._reaching_since >= self._sweep_grace):
                self._sweep_stale_claims()
            self._enqueue_due_runs()
            # Jobs last, so a step's run that the sweep or the pass above just changed is read
            # as they left it. Each job and each job run is isolated inside.
            jobs.enqueue_due(self._session)
            jobs.advance_running(self._session, self._job_waiting_alert)
        except Exception:
            self._reaching_since = self._last_good_start = None
            raise
        self._last_good_start = now
        if self._reaching_since is None:
            self._reaching_since = time.monotonic()

    def observe_queue(self) -> None:
        counts: dict[RunStatus, int] = {
            status: n
            for status, n in self._session.execute(
                sa.select(PipelineRun.status, sa.func.count())
                .where(PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)))
                .group_by(PipelineRun.status)
            )
        }
        for status in ACTIVE_RUN_STATUSES:
            RUNS_ACTIVE.labels(status.value).set(counts.get(status, 0))
        now = datetime.now(timezone.utc)
        # The worker's own claim filter: a retry waiting out its backoff, or a run its connection's
        # limit holds back, is queued but not yet claimable, and counting it would read as workers
        # falling behind.
        oldest = self._session.scalar(
            sa.select(sa.func.min(waiting_since(PipelineRun))).where(
                PipelineRun.status == RunStatus.QUEUED,
                sa.or_(PipelineRun.scheduled_for.is_(None), PipelineRun.scheduled_for <= now),
                may_start(),
            )
        )
        oldest = aware(oldest)
        OLDEST_QUEUED_SECONDS.set(max((now - oldest).total_seconds(), 0) if oldest else 0)
        pending, oldest_alert = self._session.execute(
            sa.select(sa.func.count(), sa.func.min(AlertDelivery.created_at)).where(AlertDelivery.status == "pending")
        ).one()
        oldest_alert = aware(oldest_alert)
        ALERTS_PENDING.set(pending)
        OLDEST_PENDING_ALERT_SECONDS.set(max((now - oldest_alert).total_seconds(), 0) if oldest_alert else 0)
        self._session.rollback()

    def check_slas(self, now: float | None = None) -> None:
        # Once a minute: an SLA is minutes or hours, and each SLA pipeline costs a query.
        now = time.monotonic() if now is None else now
        if now < self._next_sla_check:
            return
        self._next_sla_check = now + 60
        try:
            check_sla(self._session)
        except Exception:
            log.exception("Could not check SLAs")
            self._session.rollback()

    def check_key_expiry(self, now: float | None = None) -> None:
        # Hourly: the warning is two weeks ahead, so an hour late is nothing.
        now = time.monotonic() if now is None else now
        if now < self._next_key_check:
            return
        self._next_key_check = now + 3600
        try:
            check_key_expiry(self._session)
        except Exception:
            log.exception("Could not check API key expiry")
            self._session.rollback()

    def purge_processes(self, now: float | None = None) -> None:
        # Hourly: a silent process's row is kept a day.
        now = time.monotonic() if now is None else now
        if now < self._next_process_purge:
            return
        self._next_process_purge = now + 3600
        try:
            purge_silent(self._session)
        except Exception:
            log.exception("Could not remove silent processes")
            self._session.rollback()

    def purge_history(self, now: float | None = None) -> None:
        # One batch per table per tick, so a backlog (retention just switched on) drains in
        # short deletes without holding up scheduling; an hour's rest once a table is caught up.
        now = time.monotonic() if now is None else now
        purges = {
            "pipeline_runs": purge_runs,
            "job_runs": purge_job_runs,
            "audit_events": purge_audit,
            "alert_deliveries": purge_deliveries,
        }
        for table, days in self._retention.items():
            if days <= 0 or now < self._next_purge[table]:
                continue
            cutoff = datetime.now(timezone.utc) - timedelta(days=days)
            try:
                deleted = purges[table](self._session, cutoff)
            except Exception:
                log.exception("Could not purge old %s", table)
                self._session.rollback()
                deleted = 0
            if deleted:
                HISTORY_PURGED.labels(table).inc(deleted)
                log.info("Purged %d %s older than %d days", deleted, table, days)
            self._next_purge[table] = now if deleted >= PURGE_BATCH else now + 3600

    def _enqueue_due_runs(self) -> None:
        # One pass, and one latest-run query (indexed) per active pipeline: upcoming_run alone
        # says what comes next, a retry, a capped read's next part or a scheduled run. Bounded by
        # pipelines, never by run history.
        # Not one whose connection is paused or disabled: nothing is queued through it, a retry
        # or a capped read's next part included, until it is back, and then on the next tick.
        pipelines = self._session.scalars(
            sa.select(Pipeline).where(Pipeline.status == PipelineStatus.ACTIVE, ~pipeline_is_held())
        ).all()

        # The running jobs' steps, read once in a pass and only when a pipeline in it is due.
        named = functools.cache(lambda: jobs.named_by_running(self._session))

        # Each id kept apart: a commit expires every row, and one deleted since then raises on any
        # attribute, its id in the handler below included, which ended the pass for every tenant.
        for pipeline_id, pipeline in [(p.id, p) for p in pipelines]:
            try:
                self._enqueue_if_due(pipeline, named)
            except ObjectDeletedError:
                self._session.rollback()
            except Exception:
                # One pipeline's bad row (e.g. a schedule_config written before the API
                # validated it) must not stop every other tenant's schedule.
                log.exception("Could not schedule pipeline %s", pipeline_id)
                self._session.rollback()

    def _enqueue_if_due(self, pipeline: Pipeline, named: Callable[[], set[str]] | None = None) -> None:
        last_run = self._latest_run(pipeline.id)
        plan = upcoming_run(pipeline, last_run)
        if plan is None:
            return
        # A retry is queued at once, waiting out its backoff in scheduled_for, so the API sees it
        # (#126); a scheduled run or a next part only once it is due.
        if plan.kind != "retry" and plan.at > datetime.now(timezone.utc):
            return
        if jobs.still_run(self._session, [pipeline], named() if named else None):
            return

        outcome = self._try_insert_run(pipeline, scheduled_for=plan.at, attempt=plan.attempt)
        if outcome == "queued":
            RUNS_ENQUEUED.labels(plan.kind).inc()
        if outcome != "taken":
            # Queued, or held by its connection since the pass read it: neither is a slot lost.
            self._refused.pop(pipeline.id, None)
            return
        # Losing a slot to another scheduler happens once. The same slot refused tick after
        # tick means the plan never moves on (the run that took it isn't the latest this
        # scheduler reads), and the pipeline is not being scheduled: said once, loudly.
        slot, times = self._refused.get(pipeline.id, (plan.at, 0))
        times = times + 1 if slot == plan.at else 1
        self._refused[pipeline.id] = (plan.at, times)
        if times == _REFUSALS_BEFORE_WARNING:
            log.warning(
                "Pipeline %s: the run planned for %s was refused %d ticks in a row; it is not being scheduled",
                pipeline.id,
                plan.at.isoformat(),
                times,
            )

    def _sweep_stale_claims(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=self._stale_threshold)
        # Ids, not rows: a rollback after one failed claim expires everything loaded.
        stale_run_ids = self._session.scalars(sa.select(RunClaim.run_id).where(RunClaim.claimed_at < cutoff)).all()

        for run_id in stale_run_ids:
            # Each claim commits on its own: one whose reclaim raises must not abort the rest
            # of the sweep or, by escaping tick(), skip the retry pass for every tenant.
            try:
                reclaimed = self._reclaim_stale_claim(run_id, cutoff)
                self._session.commit()
                if reclaimed:
                    STALE_CLAIMS_RECLAIMED.inc()
            except Exception:
                log.exception("Could not reclaim the stale claim of run %s", run_id)
                self._session.rollback()
        try:
            failed = jobs.fail_stale_sql_runs(self._session, cutoff)
            self._session.commit()
            if failed:
                STALE_CLAIMS_RECLAIMED.inc(failed)
        except Exception:
            log.exception("Could not end the SQL steps whose workers went silent")
            self._session.rollback()

    def _reclaim_stale_claim(self, run_id, cutoff: datetime) -> bool:
        # The run's row first, then its claim: the order a cancel and a time limit take them in.
        # Claim first, a cancel of a dead worker's run and this sweep each held what the other
        # waited for. (No-op on SQLite, which the control-plane tests use.)
        run = self._session.get(PipelineRun, run_id, with_for_update=True, populate_existing=True)
        # Re-checks staleness in the delete itself: a heartbeat can refresh the claim after
        # the select, and the loaded row still says it is stale. The delete also locks the
        # row, so a heartbeat landing next sees no claim and stops.
        won = self._session.execute(
            sa.delete(RunClaim)
            .where(RunClaim.run_id == run_id, RunClaim.claimed_at < cutoff)
            .execution_options(synchronize_session=False)
        )
        if rows_changed(won) != 1:
            return False
        if run and run.status in ACTIVE_RUN_STATUSES:
            reclaim_run(self._session, run)
            return True
        return False

    def _latest_run(self, pipeline_id) -> PipelineRun | None:
        return self._session.scalar(latest(PipelineRun, PipelineRun.pipeline_id == pipeline_id))

    def _try_insert_run(self, pipeline: Pipeline, scheduled_for: datetime, attempt: int) -> str:
        # "queued"; "taken" when another scheduler has the slot or a run is active; "held" when the
        # pipeline's connection is paused or disabled as this statement sees it (or the pipeline is
        # gone since the pass read it: nothing to queue either way). The insert itself
        # carries that condition (#484): the pass's list was read before a pause that commits
        # during it, and a run inserted then would be queued in the hold.
        columns = {
            "id": sa.literal(uuid.uuid4(), type_=sa.Uuid),
            "tenant_id": sa.literal(pipeline.tenant_id, type_=sa.Uuid),
            "pipeline_id": Pipeline.id,
            "status": sa.literal(RunStatus.QUEUED, type_=PipelineRun.status.type),
            "attempt": sa.literal(attempt, type_=sa.Integer),
            "scheduled_for": sa.literal(scheduled_for, type_=sa.DateTime(timezone=True)),
            "queued_at": sa.literal(database_now(self._session), type_=sa.DateTime(timezone=True)),
        }
        try:
            with self._session.begin_nested():
                inserted = self._session.execute(
                    sa.insert(PipelineRun).from_select(
                        list(columns),
                        sa.select(*columns.values()).where(Pipeline.id == pipeline.id, ~pipeline_is_held()),
                        include_defaults=False,
                    )
                )
            self._session.commit()
            return "queued" if rows_changed(inserted) == 1 else "held"
        except IntegrityError as exc:
            # A unique violation is the expected "another scheduler took this slot" or "a run
            # is already active". Anything else (foreign key, NOT NULL) is a real failure that
            # used to vanish here, leaving the pipeline silently unscheduled; the callers'
            # per-pipeline handler logs it.
            if not is_unique_violation(exc):
                raise
            return "taken"
