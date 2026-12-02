import contextvars
import logging
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone

import sqlalchemy as sa
from prometheus_client import Counter
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from ferryman.alerts import record_run_finished
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.session import rows_changed
from ferryman.enums import ACTIVE_RUN_STATUSES, RunStatus
from ferryman.run_limits import hold

_STOP_TIMEOUT_SECONDS = 10
log = logging.getLogger(__name__)

HEARTBEAT_FAILURES = Counter(
    "ferryman_heartbeat_failures",
    "Claim heartbeats that could not reach the control-plane database. Enough in a row and "
    "the stale-claim sweep re-queues a live run.",
)


def owns_run(run_id: uuid.UUID, claim_token: uuid.UUID | None):
    return sa.exists().where(PipelineRun.id == run_id, PipelineRun.claim_token == claim_token)


class ClaimLost(Exception):
    # A fenced write matched no row: the run or the step is no longer this worker's, and it
    # writes nothing more.
    pass


def time_limit(seconds: float) -> str:
    # A time limit as its message says it, to the second: "1h 30m", "1m 30s".
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    parts = [f"{hours}h" if hours else "", f"{minutes}m" if minutes else "", f"{secs}s" if secs else ""]
    return " ".join(p for p in parts if p) or "0s"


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
        deadline: float | None = None,
        timeout_message: str = "",
        on_timeout: Callable[[], None] | None = None,
        on_lost: Callable[[], None] | None = None,
        release_hold_seconds: float | None = None,
    ) -> None:
        # How long a run this expires still counts against its connections' limits, unless its
        # executor lets go first (the stale-claim threshold; None: not at all).
        self._release_hold = release_hold_seconds
        self._engine = engine
        self._on_beat = on_beat
        self._deadline = deadline
        self._timeout_message = timeout_message
        self._on_timeout = on_timeout
        self._on_lost = on_lost
        self._timed_out = threading.Event()
        self._run_id = run_id
        self._claim_token = claim_token
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._lost = threading.Event()
        # In a copy of the creator's context, so its log lines carry the run's ids.
        self._thread = threading.Thread(
            target=contextvars.copy_context().run,
            args=(self._loop,),
            name=f"heartbeat-{run_id}",
            daemon=True,
        )

    @property
    def lost(self) -> bool:
        return self._lost.is_set()

    @property
    def timed_out(self) -> bool:
        return self._timed_out.is_set()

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
                self._run_id,
                _STOP_TIMEOUT_SECONDS,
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
        if rows_changed(result) == 0:
            self._lost.set()

    def expire(self) -> bool:
        # The run's time limit, enforced from this thread because the run's own thread may be
        # blocked in a call that never returns. Fenced like every write to the run, and it
        # revokes the token and the claim as a cancel does: the stuck thread's later writes
        # stop matching, and the pipeline is free for its retry at once.
        now = datetime.now(timezone.utc)
        with Session(self._engine) as session:
            result = session.execute(
                sa.update(PipelineRun)
                .where(
                    PipelineRun.id == self._run_id,
                    PipelineRun.claim_token == self._claim_token,
                    PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)),
                )
                .values(
                    status=RunStatus.FAILED,
                    completed_at=now,
                    error_message=self._timeout_message,
                    **hold(now, self._release_hold),
                    claim_token=None,
                    worker_id=None,
                )
                .execution_options(synchronize_session=False)
            )
            if rows_changed(result) == 1:
                session.execute(sa.delete(RunClaim).where(RunClaim.run_id == self._run_id))
                record_run_finished(session, self._run_id)
            session.commit()
        return rows_changed(result) == 1

    def _past_deadline(self) -> bool:
        if self._deadline is None or time.monotonic() < self._deadline:
            return False
        try:
            expired = self.expire()
        except Exception:
            log.exception("Run %s is past its time limit, but stopping it failed; retrying", self._run_id)
            return False
        self._deadline = None
        # A run that finished (or lost its claim) first is not stopped: nothing is canceled.
        if not expired:
            return False
        self._timed_out.set()
        self._lost.set()
        log.warning("Run %s exceeded its time limit and was stopped", self._run_id)
        if self._on_timeout is not None:
            try:
                self._on_timeout()
            except Exception:
                log.exception("Run %s: could not cancel its connectors' calls", self._run_id)
        return True

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            # Once past its limit the thread stops, beats included, so a worker whose stuck
            # call could not be canceled stops looking live and the orchestrator restarts it.
            if self._past_deadline():
                return
            try:
                self.beat()
            except Exception:
                HEARTBEAT_FAILURES.inc()
                log.exception("Heartbeat for run %s failed; retrying", self._run_id)
            # Whether or not the beat reached the database: it says the thread is turning.
            if self._on_beat is not None:
                self._on_beat()
            if self.lost:
                # Canceled, or reclaimed by the sweep. The executor reads this only between
                # records: the call it is blocked in (a merge of hours) is interrupted here,
                # as a run past its time limit is, or it would run to its end and commit for
                # a run nobody owns, with the worker claiming nothing else meanwhile.
                log.warning("Run %s is no longer this worker's; stopping its work", self._run_id)
                if self._on_lost is not None:
                    try:
                        self._on_lost()
                    except Exception:
                        log.exception("Run %s: could not cancel its connectors' calls", self._run_id)
                return
