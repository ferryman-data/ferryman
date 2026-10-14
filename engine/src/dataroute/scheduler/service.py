import logging
import time
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.enums import ACTIVE_RUN_STATUSES, PipelineStatus, RunStatus, ScheduleType
from dataroute.scheduler.evaluator import next_run_time
from dataroute.worker.cleanup import reclaim_run
from dataroute.worker.signals import ShutdownFlag

log = logging.getLogger(__name__)


def _is_unique_violation(exc: IntegrityError) -> bool:
    return getattr(exc.orig, "pgcode", None) == "23505" or "UNIQUE constraint failed" in str(exc.orig)


class SchedulerService:
    def __init__(
        self,
        session: Session,
        stale_claim_threshold_seconds: int = 600,
    ) -> None:
        self._session = session
        self._stale_threshold = stale_claim_threshold_seconds

    def run(self, interval_seconds: int = 10, shutdown: ShutdownFlag | None = None) -> None:
        while not (shutdown is not None and shutdown.is_set()):
            # One process schedules every tenant: an error must cost one tick, not the loop.
            try:
                self.tick()
            except Exception:
                log.exception("Scheduler tick failed")
                self._session.rollback()
            self._session.expire_all()
            if not (shutdown is not None and shutdown.is_set()):
                time.sleep(interval_seconds)

    def tick(self) -> None:
        self._enqueue_scheduled_runs()
        self._sweep_stale_claims()
        self._enqueue_retries()

    def _enqueue_scheduled_runs(self) -> None:
        pipelines = self._session.scalars(
            sa.select(Pipeline).where(Pipeline.status == PipelineStatus.ACTIVE)
        ).all()

        for pipeline in pipelines:
            try:
                self._enqueue_if_due(pipeline)
            except Exception:
                # One pipeline's bad row (e.g. a schedule_config written before the API
                # validated it) must not stop every other tenant's schedule.
                log.exception("Could not schedule pipeline %s", pipeline.id)
                self._session.rollback()

    def _enqueue_if_due(self, pipeline: Pipeline) -> None:
        if pipeline.schedule_type == ScheduleType.MANUAL:
            return

        last_run = self._latest_run(pipeline.id)
        if (
            last_run is not None
            and last_run.status == RunStatus.FAILED
            and last_run.attempt <= pipeline.max_retries
        ):
            # A failure with retries left belongs to the retry pass and its backoff. This
            # pass runs first in the tick, and with the SLA already breached it used to
            # queue attempt 1 at once, so backoff and max_retries never applied.
            return

        has_active_run = self._session.scalar(
            sa.select(sa.func.count()).select_from(PipelineRun).where(
                PipelineRun.pipeline_id == pipeline.id,
                PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)),
            )
        )
        if has_active_run:
            return

        duration = None
        if last_run and last_run.started_at and last_run.completed_at:
            duration = int(
                (last_run.completed_at - last_run.started_at).total_seconds()
            )

        scheduled_for = next_run_time(
            schedule_type=pipeline.schedule_type,
            schedule_config=pipeline.schedule_config,
            last_run_queued_at=last_run.queued_at if last_run else None,
            last_run_completed_at=last_run.completed_at if last_run else None,
            last_run_duration_seconds=duration,
            first_run_at=pipeline.created_at,
        )

        if scheduled_for is None:
            return
        if scheduled_for > datetime.now(timezone.utc):
            return

        self._try_insert_run(pipeline, scheduled_for=scheduled_for, attempt=1)

    def _sweep_stale_claims(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=self._stale_threshold)
        # Ids, not rows: a rollback after one failed claim expires everything loaded.
        stale_run_ids = self._session.scalars(
            sa.select(RunClaim.run_id).where(RunClaim.claimed_at < cutoff)
        ).all()

        for run_id in stale_run_ids:
            # Each claim commits on its own: one whose reclaim raises must not abort the rest
            # of the sweep or, by escaping tick(), skip the retry pass for every tenant.
            try:
                self._reclaim_stale_claim(run_id, cutoff)
                self._session.commit()
            except Exception:
                log.exception("Could not reclaim the stale claim of run %s", run_id)
                self._session.rollback()

    def _reclaim_stale_claim(self, run_id, cutoff: datetime) -> None:
        # Re-checks staleness in the delete itself: a heartbeat can refresh the claim after
        # the select, and the loaded row still says it is stale. The delete also locks the
        # row, so a heartbeat landing next sees no claim and stops.
        won = self._session.execute(
            sa.delete(RunClaim)
            .where(RunClaim.run_id == run_id, RunClaim.claimed_at < cutoff)
            .execution_options(synchronize_session=False)
        )
        if won.rowcount != 1:
            return
        run = self._session.get(PipelineRun, run_id)
        if run and run.status in ACTIVE_RUN_STATUSES:
            reclaim_run(self._session, run)

    def _enqueue_retries(self) -> None:
        # Walk the active pipelines and look at each one's latest run (indexed), rather than
        # loading every FAILED run in history every tick: the work is bounded by pipelines,
        # not by how long the system has been running.
        pipelines = self._session.scalars(
            sa.select(Pipeline).where(Pipeline.status == PipelineStatus.ACTIVE)
        ).all()
        for pipeline in pipelines:
            try:
                self._retry_if_failed(pipeline)
            except Exception:
                log.exception("Could not retry pipeline %s", pipeline.id)
                self._session.rollback()

    def _retry_if_failed(self, pipeline: Pipeline) -> None:
        run = self._latest_run(pipeline.id)
        if run is None or run.status != RunStatus.FAILED:
            return
        if run.attempt > pipeline.max_retries:
            return
        has_active = self._session.scalar(
            sa.select(sa.func.count()).select_from(PipelineRun).where(
                PipelineRun.pipeline_id == pipeline.id,
                PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)),
            )
        )
        if has_active:
            return
        delay = pipeline.retry_delay_seconds * (2 ** (run.attempt - 1))
        # Anchored on the failure, not on now: the backoff must start when the run failed,
        # not when this scheduler noticed, and every scheduler must compute the same slot
        # (the dedup index only works for slots derived from shared state, L-02). A slot
        # already in the past is simply due.
        failed_at = run.completed_at or run.queued_at
        if failed_at.tzinfo is None:
            failed_at = failed_at.replace(tzinfo=timezone.utc)
        scheduled_for = failed_at + timedelta(seconds=delay)
        self._try_insert_run(pipeline, scheduled_for=scheduled_for, attempt=run.attempt + 1)

    def _latest_run(self, pipeline_id) -> PipelineRun | None:
        return self._session.scalar(
            sa.select(PipelineRun)
            .where(PipelineRun.pipeline_id == pipeline_id)
            .order_by(PipelineRun.queued_at.desc(), PipelineRun.id.desc())
            .limit(1)
        )

    def _try_insert_run(
        self, pipeline: Pipeline, scheduled_for: datetime, attempt: int
    ) -> None:
        try:
            with self._session.begin_nested():
                run = PipelineRun(
                    tenant_id=pipeline.tenant_id,
                    pipeline_id=pipeline.id,
                    status=RunStatus.QUEUED,
                    attempt=attempt,
                    scheduled_for=scheduled_for,
                    queued_at=datetime.now(timezone.utc),
                )
                self._session.add(run)
            self._session.commit()
        except IntegrityError as exc:
            # A unique violation is the expected "another scheduler took this slot" or "a run
            # is already active". Anything else (foreign key, NOT NULL) is a real failure that
            # used to vanish here, leaving the pipeline silently unscheduled; the callers'
            # per-pipeline handler logs it.
            if not _is_unique_violation(exc):
                raise
