import contextvars
import logging
import threading
import uuid
from collections.abc import Callable
from datetime import datetime, timezone

import sqlalchemy as sa
from prometheus_client import Counter
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim

_STOP_TIMEOUT_SECONDS = 10
log = logging.getLogger(__name__)

HEARTBEAT_FAILURES = Counter(
    "dataroute_heartbeat_failures",
    "Claim heartbeats that could not reach the control-plane database. Enough in a row and "
    "the stale-claim sweep re-queues a live run.",
)


def owns_run(run_id: uuid.UUID, claim_token: uuid.UUID | None):
    return sa.exists().where(PipelineRun.id == run_id, PipelineRun.claim_token == claim_token)


class ClaimHeartbeat:
    # Refreshes run_claims.claimed_at on its own thread and connection, so a run stays
    # visibly alive through phases with no natural checkpoint: a merge is one statement
    # that can outlast the stale-claim threshold.
    def __init__(
        self,
        engine: Engine,
        run_id: uuid.UUID,
        claim_token: uuid.UUID | None,
        interval_seconds: float,
        on_beat: Callable[[], None] | None = None,
    ) -> None:
        self._engine = engine
        self._on_beat = on_beat
        self._run_id = run_id
        self._claim_token = claim_token
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._lost = threading.Event()
        # In a copy of the creator's context, so its log lines carry the run's ids.
        self._thread = threading.Thread(
            target=contextvars.copy_context().run, args=(self._loop,),
            name=f"heartbeat-{run_id}", daemon=True,
        )

    @property
    def lost(self) -> bool:
        return self._lost.is_set()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        # Bounded: a beat blocked on a hung control-plane connection would otherwise keep the
        # executor in its finally block, with no terminal status and no SIGTERM handling. The
        # thread is a daemon and stops beating once it wakes.
        self._thread.join(timeout=_STOP_TIMEOUT_SECONDS)
        if self._thread.is_alive():
            log.warning(
                "Heartbeat for run %s did not stop within %ss; abandoning it",
                self._run_id, _STOP_TIMEOUT_SECONDS,
            )

    def beat(self) -> None:
        with Session(self._engine) as session:
            result = session.execute(
                sa.update(RunClaim)
                .where(RunClaim.run_id == self._run_id, owns_run(self._run_id, self._claim_token))
                .values(claimed_at=datetime.now(timezone.utc))
                .execution_options(synchronize_session=False)
            )
            session.commit()
        if result.rowcount == 0:
            self._lost.set()

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.beat()
            except Exception:
                HEARTBEAT_FAILURES.inc()
                log.exception("Heartbeat for run %s failed; retrying", self._run_id)
            # Whether or not the beat reached the database: it says the thread is turning.
            if self._on_beat is not None:
                self._on_beat()
            if self.lost:
                log.warning("Run %s was claimed by another worker", self._run_id)
                return
