import logging
import uuid
from datetime import datetime, timezone

import sqlalchemy as sa
from prometheus_client import Counter, Gauge
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ferryman.connection_state import run_is_held
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.session import rows_changed
from ferryman.enums import RunStatus
from ferryman.ops import Progress
from ferryman.run_limits import has_room, may_start
from ferryman.worker.executor import RunExecutor
from ferryman.worker.signals import ShutdownFlag, sleep_unless_stopping
from ferryman.worker.sql_steps import SqlStepExecutor, claim_next

log = logging.getLogger(__name__)


BUSY = Gauge("ferryman_worker_busy", "1 while this worker is executing a run or a job's SQL step, else 0.")
LOOP_ERRORS = Counter(
    "ferryman_worker_loop_errors",
    "Worker loop iterations that raised: claiming or bookkeeping, not a run's own failure, which the run records.",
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
        sql_executor: SqlStepExecutor | None = None,
        process_id: uuid.UUID | None = None,
    ) -> None:
        self._session = session
        self._executor = executor
        # Jobs' SQL steps (#431), taken from their own queue. None: this worker runs none.
        self._sql_executor = sql_executor
        self._sql_first = False
        self._worker_id = worker_id
        # This worker's row in `processes`, kept on each claim. None: it reports no row.
        self._process_id = process_id
        self._poll_interval = poll_interval_seconds
        self._shutdown = shutdown_flag
        self._progress = progress
        self._claimed_token: uuid.UUID | None = None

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
            sleep_unless_stopping(self._shutdown, self._poll_interval)

    def run_once(self) -> None:
        # One piece of work an iteration, from either queue: the one asked first alternates, so a
        # queue that is never empty can't starve the other.
        self._sql_first = not self._sql_first
        if self._sql_first and self._run_sql_step():
            return
        run_id = self._try_claim_next_run()
        if run_id is not None:
            with BUSY.track_inprogress():
                self._executor.execute(run_id, self._claimed_token)
            return
        if not self._sql_first:
            self._run_sql_step()

    def _run_sql_step(self) -> bool:
        if self._sql_executor is None:
            return False
        claimed = claim_next(self._session, self._worker_id, self._process_id)
        if claimed is None:
            return False
        with BUSY.track_inprogress():
            self._sql_executor.execute(*claimed)
        return True

    def _try_claim_next_run(self) -> uuid.UUID | None:
        now = datetime.now(timezone.utc)
        # Runs a connection's limit holds back are left out here, so they never fill the ten and
        # hide a run that could start; _attempt_claim decides, under the connections' lock.
        candidates = self._session.execute(
            sa.select(PipelineRun.id, PipelineRun.pipeline_id)
            .where(
                PipelineRun.status == RunStatus.QUEUED,
                sa.or_(
                    PipelineRun.scheduled_for.is_(None),
                    PipelineRun.scheduled_for <= now,
                ),
                may_start(),
            )
            .order_by(PipelineRun.queued_at.asc())
            .limit(10)
        ).all()

        for run_id, pipeline_id in candidates:
            if self._attempt_claim(run_id, pipeline_id):
                return run_id

        return None

    def _attempt_claim(self, run_id: uuid.UUID, pipeline_id: uuid.UUID) -> bool:
        try:
            # Before the UPDATE, in its transaction: the lock is what makes the count the rule, and
            # the commit or rollback below lets it go.
            if not has_room(self._session, pipeline_id):
                self._session.rollback()
                return False
            token = uuid.uuid4()
            claimed_at = datetime.now(timezone.utc)
            result = self._session.execute(
                sa.update(PipelineRun)
                # Its connections active as this statement sees them: a pause that commits after
                # it finds a run that started just before, and that run finishes.
                .where(PipelineRun.id == run_id, PipelineRun.status == RunStatus.QUEUED, ~run_is_held())
                .values(
                    status=RunStatus.CLAIMED,
                    worker_id=self._worker_id,
                    process_id=self._process_id,
                    claim_token=token,
                    claimed_at=claimed_at,
                )
            )
            if rows_changed(result) != 1:
                self._session.rollback()
                return False

            self._session.add(
                RunClaim(
                    run_id=run_id,
                    worker_id=self._worker_id,
                    claimed_at=claimed_at,
                )
            )
            self._session.flush()

            self._session.commit()
            # For the executor: a run canceled before it reads the row has no token left there.
            self._claimed_token = token
            return True
        except IntegrityError:
            self._session.rollback()
            return False
