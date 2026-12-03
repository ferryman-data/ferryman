import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from ferryman import VERSION, processes
from ferryman.db.base import Base
from ferryman.db.models.process import Process
from ferryman.enums import ProcessRole
from ferryman.processes import ProcessBeat, purge_silent
from ferryman.utc import aware


def _rows(session):
    session.expire_all()
    return session.scalars(sa.select(Process)).all()


def test_a_beat_writes_the_process_its_row(db_engine, session):
    beat = ProcessBeat(db_engine, ProcessRole.WORKER, "w0", 30)
    beat.beat()

    (row,) = _rows(session)
    assert (row.id, row.role, row.name, row.version, row.state) == (beat.id, ProcessRole.WORKER, "w0", VERSION, {})


def test_a_later_beat_moves_last_seen_and_the_state_but_never_started(db_engine, session):
    states = iter([{"tick_errors": 0}, {"tick_errors": 2}])
    beat = ProcessBeat(db_engine, ProcessRole.SCHEDULER, "host", 30, state=lambda: next(states))
    first = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)
    with patch.object(processes, "database_now", return_value=first):
        beat.beat()
    with patch.object(processes, "database_now", return_value=first + timedelta(seconds=30)):
        beat.beat()

    (row,) = _rows(session)
    assert aware(row.started_at) == first
    assert aware(row.last_seen_at) == first + timedelta(seconds=30)
    assert row.state == {"tick_errors": 2}


def test_a_process_whose_row_was_taken_for_silent_writes_it_again_with_its_start(db_engine, session):
    beat = ProcessBeat(db_engine, ProcessRole.WORKER, "w0", 30)
    first = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    with patch.object(processes, "database_now", return_value=first):
        beat.beat()
    assert purge_silent(session, first + processes.SILENT_KEPT + timedelta(seconds=1)) == 1
    back = first + timedelta(days=2)
    with patch.object(processes, "database_now", return_value=back):
        beat.beat()

    (row,) = _rows(session)
    assert (row.id, aware(row.started_at), aware(row.last_seen_at)) == (beat.id, first, back)


def test_purge_keeps_a_process_seen_within_the_day(db_engine, session):
    beat = ProcessBeat(db_engine, ProcessRole.WORKER, "w0", 30)
    seen = datetime(2026, 12, 3, 10, 0, tzinfo=timezone.utc)
    with patch.object(processes, "database_now", return_value=seen):
        beat.beat()

    assert purge_silent(session, seen + processes.SILENT_KEPT) == 0
    assert len(_rows(session)) == 1


def test_a_failed_beat_is_logged_and_never_raised(db_engine):
    beat = ProcessBeat(db_engine, ProcessRole.WORKER, "w0", 30)
    with patch.object(beat, "beat", side_effect=RuntimeError("database away")), patch.object(processes, "log") as log:
        beat._attempt()

    log.warning.assert_called_once()


def test_the_thread_beats_and_a_clean_stop_takes_the_row(tmp_path):
    # File-backed: in-memory SQLite gives the thread's connection an empty database.
    engine = create_engine(f"sqlite:///{tmp_path / 'control.db'}")
    Base.metadata.create_all(engine)
    beat = ProcessBeat(engine, ProcessRole.WORKER, "w0", 0.05)
    beat.start()
    try:
        with Session(engine) as session:
            started = session.scalars(sa.select(Process.last_seen_at)).one()
            deadline = time.monotonic() + 5
            while session.scalars(sa.select(Process.last_seen_at)).one() == started:
                assert time.monotonic() < deadline, "the thread never beat"
                time.sleep(0.02)
                session.rollback()
    finally:
        beat.stop()

    with Session(engine) as session:
        assert session.scalars(sa.select(Process)).all() == []
    engine.dispose()
