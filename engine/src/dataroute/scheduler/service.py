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
from dataroute.worker.signals import ShutdownFlag

log = logging.getLogger(__name__)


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

        last_run = self._session.scalar(
            sa.select(PipelineRun)
            .where(PipelineRun.pipeline_id == pipeline.id)
            .order_by(PipelineRun.queued_at.desc())
            .limit(1)
        )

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
        )

        if scheduled_for is None:
            return
        if scheduled_for > datetime.now(timezone.utc):
            return

        self._try_insert_run(pipeline, scheduled_for=scheduled_for, attempt=1)

    def _sweep_stale_claims(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=self._stale_threshold)
        stale_claims = self._session.scalars(
            sa.select(RunClaim).where(RunClaim.claimed_at < cutoff)
        ).all()

        for claim in stale_claims:
            run = self._session.get(PipelineRun, claim.run_id)
            if run and run.status in ACTIVE_RUN_STATUSES:
                # Guarded write: the owner may commit a terminal status between the read
                # above and this update, and that must win. Clearing claim_token revokes
                # the old owner's fenced writes.
                requeued = self._session.execute(
                    sa.update(PipelineRun)
                    .where(
                        PipelineRun.id == run.id,
                        PipelineRun.claim_token == run.claim_token,
                        PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)),
                    )
                    .values(status=RunStatus.QUEUED, worker_id=None, claim_token=None)
                    .execution_options(synchronize_session=False)
                )
                if requeued.rowcount:
                    self._session.execute(
                        sa.update(Pipeline)
                        .where(Pipeline.id == run.pipeline_id, Pipeline.active_run_id == run.id)
                        .values(active_run_id=None)
                    )
            self._session.delete(claim)

        self._session.commit()

    def _enqueue_retries(self) -> None:
        failed_runs = self._session.scalars(
            sa.select(PipelineRun).where(PipelineRun.status == RunStatus.FAILED)
        ).all()

        for run in failed_runs:
            if not self._is_latest_run(run):
                continue
            pipeline = self._session.get(Pipeline, run.pipeline_id)
            if pipeline is None or pipeline.status != PipelineStatus.ACTIVE:
                continue
            if run.attempt > pipeline.max_retries:
                continue

            has_active = self._session.scalar(
                sa.select(sa.func.count()).select_from(PipelineRun).where(
                    PipelineRun.pipeline_id == run.pipeline_id,
                    PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)),
                )
            )
            if has_active:
                continue

            delay = pipeline.retry_delay_seconds * (2 ** (run.attempt - 1))
            scheduled_for = datetime.now(timezone.utc) + timedelta(seconds=delay)
            self._try_insert_run(pipeline, scheduled_for=scheduled_for, attempt=run.attempt + 1)

    def _is_latest_run(self, run: PipelineRun) -> bool:
        latest_id = self._session.scalar(
            sa.select(PipelineRun.id)
            .where(PipelineRun.pipeline_id == run.pipeline_id)
            .order_by(PipelineRun.queued_at.desc(), PipelineRun.id.desc())
            .limit(1)
        )
        return latest_id == run.id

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
        except IntegrityError:
            pass
