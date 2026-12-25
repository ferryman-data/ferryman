import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ferryman.api.pipelines import _assert_no_active_run, _one, _pipeline
from ferryman.api.queued import cancel_queued
from ferryman.api.schemas import RestartRequest
from ferryman.checkpoints import latest_checkpoint, since_move
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.enums import CancelCause, ReadStrategy, RunStatus
from ferryman.utc import iso

_POINTS = 20
# How far back the points are looked for: runs, not points, since many runs share one.
_SCANNED = 500


def _cursor_column(row: Pipeline) -> str | None:
    return (row.read_config or {}).get("cursor_column")


def _watermark(run: PipelineRun, cursor_column: str | None):
    # Only a watermark measured on the column the pipeline reads now can be read past.
    cp = run.checkpoint_data or {}
    if cursor_column is None or cp.get("cursor_column") != cursor_column:
        return None
    return cp.get("cursor_value")


def restart_points(db: Session, tenant_id: uuid.UUID, pipeline_id: uuid.UUID) -> list[dict]:
    # One point per distinct watermark, the latest first. A run that read nothing keeps the
    # watermark before it, so one per run offered the same restart many times, and a pipeline
    # that runs often and moves data seldom offered nothing else. The dialog shows only the
    # watermark, so two points never share one: where a capped part stopped inside a tie at it,
    # the point is that part, whose restart reads at the watermark again, which reads no less.
    row = _pipeline(db, tenant_id, pipeline_id)
    if row.read_strategy != ReadStrategy.INCREMENTAL:
        return []
    cursor_column = _cursor_column(row)
    runs = db.execute(
        latest_checkpoint(
            row.id,
            row.moved_at,
            PipelineRun.status == RunStatus.SUCCEEDED,
            columns=(PipelineRun.id, PipelineRun.completed_at, PipelineRun.checkpoint_data),
        ).limit(_SCANNED)
    )
    # Only runs that stored the watermark as the latest checkpoint did: a restart copies the value
    # as stored, and a cursor column whose type has changed (bigint to numeric leaves 41, then
    # "41") can't always be compared with what it held before. So no two points read the same,
    # and none is offered that the column as it is now may refuse.
    points: dict[str, dict] = {}
    held: dict[str, int] = {}
    partial = set()
    kind = None
    for run_id, completed_at, checkpoint in runs:
        if checkpoint.get("cursor_column") != cursor_column or checkpoint.get("cursor_value") is None:
            continue
        value = checkpoint["cursor_value"]
        if kind is None:
            kind = type(value)
        if type(value) is not kind:
            continue
        text = str(value)
        stopped_in_a_tie = checkpoint.get("resume") is not None
        if text not in points:
            if len(points) == _POINTS:
                continue
            points[text] = {"cursor_text": text}
            held[text] = 0
        # Named by the earliest run found holding the watermark, the one that reached it,
        # unless a capped part did. later_runs counts the runs after the one named.
        if held[text] == 0 or stopped_in_a_tie or text not in partial:
            points[text].update(run_id=run_id, completed_at=completed_at, cursor_value=value, later_runs=held[text])
        held[text] += 1
        if stopped_in_a_tie:
            partial.add(text)
    return list(points.values())


# Why a restart from the beginning is kept until a run succeeds: the pipeline's checkpoint, and
# every run before it, describe a place it reads from no longer (#130) or a table that is gone.
_KEPT = {
    "connection": "Its connection moved",
    "table": "A delete that did not finish may have dropped its destination table",
}


def _kept(row: Pipeline) -> str | None:
    return _KEPT.get((row.restart_from or {}).get("because", ""))


def set_restart(db: Session, tenant_id: uuid.UUID, pipeline_id: uuid.UUID, payload: RestartRequest) -> dict:
    # Locked like the status changes, so a delete in progress isn't given a restart.
    row = _pipeline(db, tenant_id, pipeline_id, lock=True)
    kept = _kept(row)
    if kept is not None:
        if payload.from_ == "start":
            return _one(db, row)
        raise HTTPException(
            status_code=409,
            detail=f"{kept}, so it restarts from the beginning: no run before that can be read past",
        )
    if row.read_strategy == ReadStrategy.FULL_LOAD:
        raise HTTPException(
            status_code=400,
            detail="A FULL_LOAD pipeline reads the whole table on every run; there is nothing to restart",
        )
    # Like a behavior edit: the run in progress has already read where it starts from. A retry
    # waiting out its backoff is replaced by the restart.
    cancel_queued(
        db, [row.id], "Canceled: the pipeline was set to restart", cause=CancelCause.RESTART, waiting_only=True
    )
    _assert_no_active_run(db, row.id)
    now = datetime.now(timezone.utc).isoformat()
    restart: dict[str, Any]
    if payload.from_ == "start":
        restart = {"from": "start", "set_at": now}
    else:
        if row.read_strategy != ReadStrategy.INCREMENTAL:
            raise HTTPException(
                status_code=400,
                detail="A CDC pipeline can only restart from the beginning: its replication slot "
                "no longer holds older changes",
            )
        if payload.run_id is None:
            raise HTTPException(status_code=400, detail="Choose the run to restart from")
        run = db.get(PipelineRun, payload.run_id)
        if (
            run is not None
            and run.pipeline_id == row.id
            and db.scalar(select(PipelineRun.id).where(PipelineRun.id == run.id, since_move(row.moved_at))) is None
        ):
            raise HTTPException(
                status_code=400,
                detail="That run is from before the pipeline's connection moved: it read from the old place",
            )
        cursor_column = _cursor_column(row)
        value = None
        if run is not None and run.pipeline_id == row.id and run.status == RunStatus.SUCCEEDED:
            value = _watermark(run, cursor_column)
        if run is None or value is None:
            raise HTTPException(
                status_code=400,
                detail=f"That run left no watermark for cursor column {cursor_column!r} to restart from",
            )
        # Copied, so the run can be purged and the restart still means the same thing.
        restart = {
            "from": "run",
            "run_id": str(run.id),
            "cursor_column": cursor_column,
            "cursor_value": value,
            # A capped part that stopped inside a tie: the restart reads at its watermark again.
            "partial_watermark": (run.checkpoint_data or {}).get("resume") is not None,
            "completed_at": iso(run.completed_at),
            "set_at": now,
        }
    row.restart_from = restart
    row.restart_id = uuid.uuid4()
    db.commit()
    db.refresh(row)
    return _one(db, row)


def cancel_restart(db: Session, tenant_id: uuid.UUID, pipeline_id: uuid.UUID) -> dict:
    row = _pipeline(db, tenant_id, pipeline_id, lock=True)
    if row.restart_from is None:
        raise HTTPException(status_code=404, detail="No restart is pending")
    kept = _kept(row)
    if kept is not None:
        raise HTTPException(
            status_code=409,
            detail=f"{kept}, so it restarts from the beginning: its checkpoint no longer holds and can't be kept",
        )
    # A run already under way keeps the start it read; clearing restart_id means its success
    # can't clear a restart set after this one.
    row.restart_from = None
    row.restart_id = None
    db.commit()
    db.refresh(row)
    return _one(db, row)
