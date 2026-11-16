import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select

from ferryman.api.pipelines import _assert_no_active_run, _one
from ferryman.api.queued import cancel_queued
from ferryman.checkpoints import since_move
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.enums import ReadStrategy, RunStatus

_POINTS = 20


def _pipeline(db, tenant_id, pipeline_id, lock=False) -> Pipeline:
    row = db.get(Pipeline, pipeline_id, with_for_update=lock)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    return row


def _cursor_column(row: Pipeline) -> str | None:
    return (row.read_config or {}).get("cursor_column")


def _watermark(run: PipelineRun, cursor_column: str | None):
    # Only a watermark measured on the column the pipeline reads now can be read past.
    cp = run.checkpoint_data or {}
    if cursor_column is None or cp.get("cursor_column") != cursor_column:
        return None
    return cp.get("cursor_value")


def restart_points(db, tenant_id, pipeline_id) -> list[dict]:
    row = _pipeline(db, tenant_id, pipeline_id)
    if row.read_strategy != ReadStrategy.INCREMENTAL:
        return []
    cursor_column = _cursor_column(row)
    runs = db.scalars(
        select(PipelineRun)
        .where(
            PipelineRun.pipeline_id == row.id,
            PipelineRun.status == RunStatus.SUCCEEDED,
            PipelineRun.checkpoint_data.is_not(None),
            since_move(row.moved_at),
        )
        .order_by(PipelineRun.queued_at.desc(), PipelineRun.id.desc())
        .limit(_POINTS * 3)
    )
    points = []
    for run in runs:
        value = _watermark(run, cursor_column)
        if value is not None:
            points.append({"run_id": run.id, "completed_at": run.completed_at, "cursor_value": value})
    return points[:_POINTS]


def _moved(row: Pipeline) -> bool:
    # A restart from the beginning set because the pipeline's connection moved (#130): its
    # checkpoint, and every run before it, describe the old place.
    return (row.restart_from or {}).get("because") == "connection"


def set_restart(db, tenant_id, pipeline_id, payload) -> dict:
    # Locked like the status changes, so a delete in progress isn't given a restart.
    row = _pipeline(db, tenant_id, pipeline_id, lock=True)
    if _moved(row):
        if payload.from_ == "start":
            return _one(db, row)
        raise HTTPException(
            status_code=409,
            detail="Its connection moved, so it restarts from the beginning: no run before that read "
            "from where it reads now",
        )
    if row.read_strategy == ReadStrategy.FULL_LOAD:
        raise HTTPException(
            status_code=400,
            detail="A FULL_LOAD pipeline reads the whole table on every run; there is nothing to restart",
        )
    # Like a behavior edit: the run in progress has already read where it starts from. A retry
    # waiting out its backoff is replaced by the restart.
    cancel_queued(db, [row.id], "Canceled: the pipeline was set to restart", waiting_only=True)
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
        if value is None:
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
            "completed_at": run.completed_at.isoformat() if run.completed_at else None,
            "set_at": now,
        }
    row.restart_from = restart
    row.restart_id = uuid.uuid4()
    db.commit()
    db.refresh(row)
    return _one(db, row)


def cancel_restart(db, tenant_id, pipeline_id) -> dict:
    row = _pipeline(db, tenant_id, pipeline_id, lock=True)
    if row.restart_from is None:
        raise HTTPException(status_code=404, detail="No restart is pending")
    if _moved(row):
        raise HTTPException(
            status_code=409,
            detail="Its connection moved, so it restarts from the beginning: its checkpoint describes the "
            "old place and can't be kept",
        )
    # A run already under way keeps the start it read; clearing restart_id means its success
    # can't clear a restart set after this one.
    row.restart_from = None
    row.restart_id = None
    db.commit()
    db.refresh(row)
    return _one(db, row)
