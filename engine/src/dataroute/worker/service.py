import logging
import time
import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from prometheus_client import Counter, Gauge
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.enums import RunStatus
from dataroute.ops import Progress
from dataroute.worker.executor import RunExecutor
from dataroute.worker.signals import ShutdownFlag

log = logging.getLogger(__name__)

_SHUTDOWN_POLL_SECONDS = 1.0

BUSY = Gauge("dataroute_worker_busy", "1 while this worker is executing a run, else 0.")
LOOP_ERRORS = Counter(
    "dataroute_worker_loop_errors",
    "Worker loop iterations that raised: claiming or bookkeeping, not a run's own failure, "
    "which the run records.",
)


class BatchWorker:
    def __init__(
        self,
        session: Session,
        executor: RunExecutor,
        worker_id: str,
        poll_interval_seconds: int,
        shutdown_flag: ShutdownFlag,
        progress: Progress | None = None,
    ) -> None:
        self._session = session
        self._executor = executor
        self._worker_id = worker_id
        self._poll_interval = poll_interval_seconds
        self._shutdown = shutdown_flag
        self._progress = progress

    def run(self) -> None:
        while not self._shutdown.is_set():
            if self._progress is not None:
                self._progress.beat()
            try:
                self.run_once()
            except Exception:
                LOOP_ERRORS.inc()
                log.exception("Worker iteration failed")
                self._session.rollback()
            self._session.expire_all()
            self._sleep_unless_stopping()

    def _sleep_unless_stopping(self) -> None:
        # One time.sleep(poll_interval) resumes after the signal handler returns (PEP 475), so
        # SIGTERM during an idle poll left the process lingering for the whole interval.
        # Short slices re-read the flag; unlike Event.set() from a handler this can't deadlock.
        deadline = time.monotonic() + self._poll_interval
        while not self._shutdown.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(remaining, _SHUTDOWN_POLL_SECONDS))

    def run_once(self) -> None:
        run_id = self._try_claim_next_run()
        if run_id is not None:
            with BUSY.track_inprogress():
                self._executor.execute(run_id)

    def _try_claim_next_run(self) -> uuid.UUID | None:
        now = datetime.now(timezone.utc)
        candidate_ids = self._session.scalars(
            sa.select(PipelineRun.id)
            .where(
                PipelineRun.status == RunStatus.QUEUED,
                sa.or_(
                    PipelineRun.scheduled_for.is_(None),
                    PipelineRun.scheduled_for <= now,
                ),
            )
            .order_by(PipelineRun.queued_at.asc())
            .limit(10)
        ).all()

        for run_id in candidate_ids:
            if self._attempt_claim(run_id):
                return run_id

        return None

    def _attempt_claim(self, run_id: uuid.UUID) -> bool:
        try:
            result = self._session.execute(
                sa.update(PipelineRun)
                .where(PipelineRun.id == run_id, PipelineRun.status == RunStatus.QUEUED)
                .values(
                    status=RunStatus.CLAIMED, worker_id=self._worker_id, claim_token=uuid.uuid4()
                )
            )
            if result.rowcount != 1:
                self._session.rollback()
                return False

            self._session.add(
                RunClaim(
                    run_id=run_id,
                    worker_id=self._worker_id,
                    claimed_at=datetime.now(timezone.utc),
                )
            )
            self._session.flush()

            self._session.commit()
            return True
        except IntegrityError:
            self._session.rollback()
            return False
