import uuid
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from dataroute.connectors.registry import get_registry
from dataroute.connectors.validation import validate_capabilities
from dataroute.db.models.destination_config import DestinationConfig
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.db.models.source_config import SourceConfig
from dataroute.enums import (
    ACTIVE_RUN_STATUSES,
    DeleteStrategy,
    PipelineStatus,
    ReadStrategy,
    ScheduleType,
    WriteMode,
)
from dataroute.errors import PipelineConfigError


def _config_row(session, model, tenant_id, cid, label):
    row = session.get(model, cid)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=400, detail=f"{label} connection not found")
    return row


def _connectors(session, tenant_id, source_id, dest_id):
    sc = _config_row(session, SourceConfig, tenant_id, source_id, "source")
    dc = _config_row(session, DestinationConfig, tenant_id, dest_id, "destination")
    registry = get_registry()
    try:
        src = registry.get_source(sc.connector)
    except KeyError:
        raise HTTPException(status_code=400, detail=f"Unknown source connector: {sc.connector}")
    try:
        dst = registry.get_destination(dc.connector)
    except KeyError:
        raise HTTPException(status_code=400, detail=f"Unknown destination connector: {dc.connector}")
    return src, dst


def _enums(read_strategy, write_mode, delete_strategy, schedule_type=None):
    try:
        out = [
            ReadStrategy(read_strategy),
            WriteMode(write_mode),
            DeleteStrategy(delete_strategy),
        ]
        if schedule_type is not None:
            out.append(ScheduleType(schedule_type))
        return out
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid value: {exc}")


def _serialize(p) -> dict:
    return {
        "id": str(p.id),
        "name": p.name,
        "description": p.description,
        "source_connection_id": str(p.source_config_id),
        "destination_connection_id": str(p.destination_config_id),
        "stream": p.stream,
        "read_strategy": p.read_strategy.value,
        "write_mode": p.write_mode.value,
        "delete_strategy": p.delete_strategy.value,
        "primary_key_columns": p.primary_key_columns,
        "read_config": p.read_config,
        "schedule_type": p.schedule_type.value,
        "schedule_config": p.schedule_config,
        "status": p.status.value,
    }


def validate_pipeline(session, tenant_id, payload) -> dict:
    src, dst = _connectors(
        session, tenant_id, payload.source_connection_id, payload.destination_connection_id
    )
    read_strategy, write_mode, delete_strategy = _enums(
        payload.read_strategy, payload.write_mode, payload.delete_strategy
    )
    spec = SimpleNamespace(
        read_strategy=read_strategy,
        write_mode=write_mode,
        delete_strategy=delete_strategy,
        primary_key_columns=payload.primary_key_columns,
    )
    try:
        validate_capabilities(spec, src, dst)
    except PipelineConfigError as exc:
        return {"valid": False, "errors": [str(exc)]}
    return {"valid": True, "errors": []}


def create_pipeline(session, tenant_id, payload) -> dict:
    src, dst = _connectors(
        session, tenant_id, payload.source_connection_id, payload.destination_connection_id
    )
    read_strategy, write_mode, delete_strategy, schedule_type = _enums(
        payload.read_strategy, payload.write_mode, payload.delete_strategy, payload.schedule_type
    )
    spec = SimpleNamespace(
        read_strategy=read_strategy,
        write_mode=write_mode,
        delete_strategy=delete_strategy,
        primary_key_columns=payload.primary_key_columns,
    )
    try:
        validate_capabilities(spec, src, dst)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    row = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        name=payload.name,
        description=payload.description,
        source_config_id=payload.source_connection_id,
        destination_config_id=payload.destination_connection_id,
        stream=payload.stream,
        read_strategy=read_strategy,
        primary_key_columns=payload.primary_key_columns,
        read_config=payload.read_config,
        write_mode=write_mode,
        delete_strategy=delete_strategy,
        schedule_type=schedule_type,
        schedule_config=payload.schedule_config,
        status=PipelineStatus.ACTIVE,
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="A pipeline with this name already exists")
    session.refresh(row)
    return _serialize(row)


def list_pipelines(session, tenant_id) -> list[dict]:
    rows = session.scalars(select(Pipeline).where(Pipeline.tenant_id == tenant_id))
    return [_serialize(p) for p in rows]


def get_pipeline(session, tenant_id, pipeline_id) -> dict:
    row = session.get(Pipeline, pipeline_id)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    return _serialize(row)


_BEHAVIOUR_FIELDS = (
    "read_strategy",
    "write_mode",
    "delete_strategy",
    "primary_key_columns",
    "read_config",
)


def update_pipeline(session, tenant_id, pipeline_id, payload) -> dict:
    row = session.get(Pipeline, pipeline_id)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Pipeline not found")

    patch = payload.model_dump(exclude_unset=True)
    merged = {f: patch.get(f, getattr(row, f)) for f in _BEHAVIOUR_FIELDS}

    read_strategy, write_mode, delete_strategy, schedule_type = _enums(
        merged["read_strategy"],
        merged["write_mode"],
        merged["delete_strategy"],
        patch.get("schedule_type", row.schedule_type),
    )

    # The executor has already read config for an in-flight run, so a behaviour change
    # would only surface on the next one. Compare merged-vs-current so a no-op patch
    # (or a name/schedule edit) is never blocked.
    changed_behaviour = (
        read_strategy != row.read_strategy
        or write_mode != row.write_mode
        or delete_strategy != row.delete_strategy
        or merged["primary_key_columns"] != row.primary_key_columns
        or merged["read_config"] != row.read_config
    )
    if changed_behaviour:
        active = session.scalar(
            select(PipelineRun.id).where(
                PipelineRun.pipeline_id == pipeline_id,
                PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)),
            )
        )
        if active is not None:
            raise HTTPException(
                status_code=409,
                detail="Cannot change pipeline behaviour while a run is in progress",
            )

    src, dst = _connectors(session, tenant_id, row.source_config_id, row.destination_config_id)
    spec = SimpleNamespace(
        read_strategy=read_strategy,
        write_mode=write_mode,
        delete_strategy=delete_strategy,
        primary_key_columns=merged["primary_key_columns"],
    )
    try:
        validate_capabilities(spec, src, dst)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if read_strategy == ReadStrategy.INCREMENTAL and not (merged["read_config"] or {}).get(
        "cursor_column"
    ):
        raise HTTPException(
            status_code=400,
            detail="read_config.cursor_column is required for INCREMENTAL pipelines",
        )

    row.read_strategy = read_strategy
    row.write_mode = write_mode
    row.delete_strategy = delete_strategy
    row.schedule_type = schedule_type
    row.primary_key_columns = merged["primary_key_columns"]
    row.read_config = merged["read_config"]
    if "name" in patch:
        row.name = patch["name"]
    if "description" in patch:
        row.description = patch["description"]
    if "schedule_config" in patch:
        row.schedule_config = patch["schedule_config"]

    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="A pipeline with this name already exists")
    session.refresh(row)
    return _serialize(row)


def set_status(session, tenant_id, pipeline_id, status: PipelineStatus) -> dict:
    row = session.get(Pipeline, pipeline_id)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    row.status = status
    session.commit()
    session.refresh(row)
    return _serialize(row)


def delete_pipeline(session, tenant_id, pipeline_id) -> None:
    row = session.get(Pipeline, pipeline_id)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    _delete_rows(session, row)


# Children are removed explicitly rather than by ON DELETE CASCADE: SQLite does not enforce
# foreign keys without PRAGMA foreign_keys=ON, so a DB-level cascade would go unexercised by
# the control-plane tests.
def _delete_rows(session, row) -> None:
    run_ids = session.scalars(
        select(PipelineRun.id).where(PipelineRun.pipeline_id == row.id)
    ).all()
    if run_ids:
        session.execute(sa_delete(RunClaim).where(RunClaim.run_id.in_(run_ids)))
    session.execute(sa_delete(PipelineRun).where(PipelineRun.pipeline_id == row.id))
    session.delete(row)
    session.commit()
