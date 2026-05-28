import time
import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.enums import RunStatus
from dataroute.worker.executor import RunExecutor
from dataroute.worker.signals import ShutdownFlag


class BatchWorker:
    def __init__(
        self,
        session: Session,
        executor: RunExecutor,
        worker_id: str,
        poll_interval_seconds: int,
        shutdown_flag: ShutdownFlag,
    ) -> None:
        self._session = session
        self._executor = executor
        self._worker_id = worker_id
        self._poll_interval = poll_interval_seconds
        self._shutdown = shutdown_flag

    def run(self) -> None:
        while not self._shutdown.is_set():
            self.run_once()
            if not self._shutdown.is_set():
                time.sleep(self._poll_interval)

    def run_once(self) -> None:
        run_id = self._try_claim_next_run()
        if run_id is not None:
            self._executor.execute(run_id)

    def _try_claim_next_run(self) -> uuid.UUID | None:
        candidates = self._session.scalars(
            sa.select(PipelineRun)
            .where(PipelineRun.status == RunStatus.QUEUED)
            .order_by(PipelineRun.queued_at.asc())
            .limit(10)
        ).all()

        for run in candidates:
            claimed = self._attempt_claim(run)
            if claimed:
                return run.id

        return None

    def _attempt_claim(self, run: PipelineRun) -> bool:
        try:
            self._session.add(
                RunClaim(
                    run_id=run.id,
                    worker_id=self._worker_id,
                    claimed_at=datetime.now(timezone.utc),
                )
            )
            self._session.flush()

            self._session.execute(
                sa.update(PipelineRun)
                .where(PipelineRun.id == run.id)
                .values(status=RunStatus.CLAIMED, worker_id=self._worker_id)
            )
            self._session.commit()
            return True
        except IntegrityError:
            self._session.rollback()
            return False
