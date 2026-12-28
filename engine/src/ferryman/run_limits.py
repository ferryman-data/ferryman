import hashlib
import uuid
from collections.abc import Collection, Iterable
from datetime import datetime, timedelta, timezone
from typing import cast

import sqlalchemy as sa
from sqlalchemy.orm import Session, aliased

from ferryman.connection_state import run_is_held
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.enums import HELD_RUN_STATUSES

# A connection's max_concurrent_runs: the most runs that read or write through it at one time.
# A run counts while a worker holds it (HELD_RUN_STATUSES), once for a pipeline that uses one
# connection for both ends. One ended from outside its worker (canceled, or expired at its time
# limit) counts on until that worker has let go, or its releasing_until has passed.

_HELD = sorted(HELD_RUN_STATUSES, key=lambda status: status.value)


def _uses(pipeline, connection) -> sa.ColumnElement[bool]:
    return sa.or_(pipeline.source_config_id == connection.id, pipeline.destination_config_id == connection.id)


def _holds(run, now: datetime | None) -> sa.ColumnElement[bool]:
    return sa.or_(run.status.in_(_HELD), run.releasing_until > (now or datetime.now(timezone.utc)))


def waiting_since(run) -> sa.ColumnElement[datetime]:
    # When a worker could first have claimed a queued run or SQL step attempt: a retry is queued
    # before it is due, and its backoff is no wait for a worker.
    return sa.case((run.scheduled_for > run.queued_at, run.scheduled_for), else_=run.queued_at)


def may_start(now: datetime | None = None) -> sa.ColumnElement[bool]:
    # For a select from PipelineRun: no connection of the run's pipeline that has a limit already
    # holds that many runs. The worker's candidates and the scheduler's queue age share it; the
    # claim itself decides with has_room, under the lock.
    connection = aliased(Connection)
    own = aliased(Pipeline)
    other = aliased(Pipeline)
    run = aliased(PipelineRun)
    holding = (
        sa.select(sa.func.count())
        .select_from(run)
        .join(other, other.id == run.pipeline_id)
        .where(_holds(run, now), _uses(other, connection))
        .correlate(connection)
        .scalar_subquery()
    )
    full = (
        sa.select(sa.literal(1))
        .select_from(own)
        .join(connection, _uses(own, connection))
        .where(
            own.id == PipelineRun.pipeline_id,
            connection.max_concurrent_runs.is_not(None),
            holding >= connection.max_concurrent_runs,
        )
        .correlate(PipelineRun)
    )
    # And none is paused or disabled: a held run stays queued until its connection is back.
    return sa.and_(~run_is_held(), ~full.exists())


def held(session: Session, connection_ids: Collection[uuid.UUID], now: datetime | None = None) -> dict[uuid.UUID, int]:
    counts = dict.fromkeys(connection_ids, 0)
    if not counts:
        return counts
    rows = session.execute(
        sa.select(Connection.id, sa.func.count())
        .select_from(PipelineRun)
        .join(Pipeline, Pipeline.id == PipelineRun.pipeline_id)
        .join(Connection, _uses(Pipeline, Connection))
        .where(_holds(PipelineRun, now), Connection.id.in_(counts))
        .group_by(Connection.id)
    ).all()
    counts.update((connection_id, count) for connection_id, count in rows)
    return counts


def limited(session: Session, pipeline_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, list[Connection]]:
    # Each pipeline's connections that have a limit, the source's first; a pipeline with none is absent.
    if not pipeline_ids:
        return {}
    rows = session.execute(
        sa.select(Pipeline.id, Pipeline.source_config_id, Connection)
        .join(Connection, _uses(Pipeline, Connection))
        .where(Pipeline.id.in_(pipeline_ids), Connection.max_concurrent_runs.is_not(None))
        # As they are now, not as this session loaded them: has_room reads them a second time.
        .execution_options(populate_existing=True)
    ).all()
    found: dict[uuid.UUID, list[Connection]] = {}
    for pipeline_id, _source_id, connection in sorted(rows, key=lambda row: row[2].id != row[1]):
        found.setdefault(pipeline_id, []).append(connection)
    return found


def hold(now: datetime, seconds: float | None) -> dict:
    # The values, for the UPDATE that ends a run from outside its worker (a cancel, its time
    # limit): until when it still counts and the claim that was ended, if a worker held it as the
    # row stands, else nothing. One statement with the ending, so the run never leaves the count
    # in between; the CASEs read the row as it was.
    if not seconds:
        return {"releasing_until": sa.null(), "releasing_token": sa.null()}
    was_held = PipelineRun.status.in_(_HELD)
    return {
        "releasing_until": sa.case((was_held, now + timedelta(seconds=seconds)), else_=sa.null()),
        "releasing_token": sa.case((was_held, PipelineRun.claim_token), else_=sa.null()),
    }


def let_go(session: Session, run_id: uuid.UUID, claim_token: uuid.UUID) -> None:
    # By the execution whose claim was ended, once nothing of it is open. Another claim's hold on
    # the same row matches nothing.
    session.execute(
        sa.update(PipelineRun)
        .where(PipelineRun.id == run_id, PipelineRun.releasing_token == claim_token)
        .values(releasing_until=None, releasing_token=None)
        .execution_options(synchronize_session=False)
    )


def holding(now: datetime | None = None) -> sa.ColumnElement[bool]:
    # A run still holding its place after its ending: not to be deleted or purged meanwhile.
    return PipelineRun.releasing_until > (now or datetime.now(timezone.utc))


def lock_key(connection_id: uuid.UUID) -> int:
    digest = hashlib.sha256(b"run-limit:" + connection_id.bytes).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def lock(session: Session, connection_ids: Iterable[uuid.UUID]) -> None:
    # Held to the end of the transaction: two claims that count one connection's runs go one after
    # the other, so the second sees the first's claim. In id order, so two claims that each need the
    # same two connections never wait on each other. (No-op on SQLite, which the control-plane
    # tests use; real on Postgres.)
    if session.get_bind().dialect.name != "postgresql":
        return
    for connection_id in sorted(connection_ids):
        session.execute(sa.select(sa.func.pg_advisory_xact_lock(lock_key(connection_id))))


def has_room(session: Session, pipeline_id: uuid.UUID) -> bool:
    # The rule a claim follows, in the claim's own transaction and before its UPDATE: lock, then
    # read the limits and count. Never a count or a limit read before the lock: an edit that
    # lowered the limit while this waited would be missed (it takes the same lock, so it also
    # waits for a claim counting against the limit it replaces).
    before = limited(session, [pipeline_id]).get(pipeline_id, [])
    if not before:
        return True
    locked = {c.id for c in before}
    lock(session, locked)
    connections = limited(session, [pipeline_id]).get(pipeline_id, [])
    # Another of its connections was given a limit meanwhile: no lock is held for that one, and
    # taking it now would be out of id order. The next poll reads both.
    if not {c.id for c in connections} <= locked:
        return False
    counts = held(session, [c.id for c in connections])
    return all(counts[c.id] < cast(int, c.max_concurrent_runs) for c in connections)
