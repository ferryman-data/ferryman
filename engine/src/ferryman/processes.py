import contextvars
import logging
import threading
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
        self._attempt()
        self._thread.start()

    def stop(self) -> None:
        # A clean stop takes its row with it, so the page lists a silent row only for a process
        # that never said it was going.
        self._stop.set()
        self._thread.join(timeout=_STOP_TIMEOUT_SECONDS)
        if self._thread.is_alive():
            log.warning("The process's heartbeat did not stop within %ss; leaving its row", _STOP_TIMEOUT_SECONDS)
            return
        try:
            with Session(self._engine) as session:
                session.execute(sa.delete(Process).where(Process.id == self._id))
                session.commit()
        except Exception:
            log.warning("Could not remove this process's row; it will show as not responding", exc_info=True)

    def beat(self) -> None:
        state = self._state() if self._state is not None else {}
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
        while not self._stop.wait(self._interval):
            self._attempt()


def purge_silent(session: Session, now: datetime | None = None) -> int:
    now = database_now(session) if now is None else now
    result = session.execute(
        sa.delete(Process).where(Process.last_seen_at < now - SILENT_KEPT).execution_options(synchronize_session=False)
    )
    session.commit()
    return rows_changed(result)
