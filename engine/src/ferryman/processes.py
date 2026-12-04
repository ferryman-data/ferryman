import contextvars
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from ferryman import VERSION
from ferryman.db.models.process import Process
from ferryman.db.session import database_now, rows_changed
from ferryman.enums import ProcessRole

log = logging.getLogger(__name__)

# How long a row whose process went silent stays, for someone to see that it did.
SILENT_KEPT = timedelta(days=1)

_STOP_TIMEOUT_SECONDS = 5

State = Callable[[], dict]


def _resident_bytes() -> int | None:
    # The memory this process holds now, as Linux counts it. Elsewhere (a laptop's macOS) there is
    # no such file and no figure, never a guess: getrusage gives only the peak.
    try:
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None


class Usage:
    # What the process itself can say of its memory and CPU, with no dependency: its resident
    # memory, and the CPU time it used since the last reading as a share of one core over that
    # time (a run on four threads can pass 100). The process's, never its container's: the limit,
    # throttling, restarts and OOM kills are the platform's to report.
    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        cpu: Callable[[], float] = time.process_time,
        memory: Callable[[], int | None] = _resident_bytes,
    ) -> None:
        self._clock = clock
        self._cpu = cpu
        self._memory = memory
        self._at = clock()
        self._used = cpu()

    def read(self) -> dict:
        at, used = self._clock(), self._cpu()
        elapsed = at - self._at
        percent = round(100 * (used - self._used) / elapsed, 1) if elapsed > 0 else None
        self._at, self._used = at, used
        return {"memory_bytes": self._memory(), "cpu_percent": percent}


class ProcessBeat:
    # Says that this process is running, in its row of `processes`, from a thread and a connection
    # of its own: a worker's loop is inside one run for hours, and the row must not wait for it.
    # What the page shows is never what the process depends on: a beat that fails is logged and
    # tried again, and never stops or slows the work.
    def __init__(
        self,
        engine: Engine,
        role: ProcessRole,
        name: str,
        interval_seconds: float,
        state: State | None = None,
    ) -> None:
        self._engine = engine
        self._id = uuid.uuid4()
        self._role = role
        self._name = name
        self._interval = interval_seconds
        self._state = state
        self._usage = Usage()
        self._started: datetime | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=contextvars.copy_context().run,
            args=(self._loop,),
            name="process-beat",
            daemon=True,
        )

    @property
    def id(self) -> uuid.UUID:
        return self._id

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        # A clean stop takes its row with it, so the page lists a silent row only for a process
        # that never said it was going. The thread removes it: a statement the database holds up
        # then costs the stop no more than this wait, and the row shows as not responding.
        self._stop.set()
        self._thread.join(timeout=_STOP_TIMEOUT_SECONDS)
        if self._thread.is_alive():
            log.warning("The process's heartbeat did not stop within %ss; leaving its row", _STOP_TIMEOUT_SECONDS)

    def _remove(self) -> None:
        try:
            with Session(self._engine) as session:
                session.execute(sa.delete(Process).where(Process.id == self._id))
                session.commit()
        except Exception:
            log.warning("Could not remove this process's row; it will show as not responding", exc_info=True)

    def beat(self) -> None:
        state = {**(self._state() if self._state is not None else {}), **self._usage.read()}
        with Session(self._engine) as session:
            now = database_now(session)
            result = session.execute(
                sa.update(Process)
                .where(Process.id == self._id)
                .values(last_seen_at=now, state=state)
                .execution_options(synchronize_session=False)
            )
            # No row yet, or the scheduler took it for silent while the database was away.
            if rows_changed(result) == 0:
                self._started = self._started or now
                session.add(
                    Process(
                        id=self._id,
                        role=self._role,
                        name=self._name,
                        version=VERSION,
                        started_at=self._started,
                        last_seen_at=now,
                        state=state,
                    )
                )
            session.commit()

    def _attempt(self) -> None:
        try:
            self.beat()
        except Exception:
            log.warning("Could not record this process's heartbeat; retrying", exc_info=True)

    def _loop(self) -> None:
        # Every statement is the thread's, the first beat too: the process's own work never waits
        # for this table.
        self._attempt()
        while not self._stop.wait(self._interval):
            self._attempt()
        self._remove()


def purge_silent(session: Session, now: datetime | None = None) -> int:
    now = database_now(session) if now is None else now
    # Never waits for a row: one a stopped process still holds locked, mid-beat, is left for the
    # next pass. The scheduler calls this from its loop, which monitoring must never hold up.
    silent = sa.select(Process.id).where(Process.last_seen_at < now - SILENT_KEPT).with_for_update(skip_locked=True)
    result = session.execute(
        sa.delete(Process).where(Process.id.in_(silent)).execution_options(synchronize_session=False)
    )
    session.commit()
    return rows_changed(result)
