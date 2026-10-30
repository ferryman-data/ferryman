import uuid
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import delete as sa_delete
from sqlalchemy import update as sa_update
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from dataroute.api.connection_access import require_use
from dataroute.api.connections import targets_on
from dataroute.connectors.registry import get_registry
from dataroute.connectors.validation import (
    apply_namespace,
    apply_read_options,
    check_name_lengths,
    check_target_table,
    database_of,
    effective_source,
    effective_target,
    validate_capabilities,
    validate_row_cap,
    validate_source_stream,
    validate_target_config,
)
from dataroute.db.models.connection import Connection
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.run_claim import RunClaim
from dataroute.enums import (
    ACTIVE_RUN_STATUSES,
    DeleteStrategy,
    DiscoveryMode,
    PipelineStatus,
    ReadStrategy,
    ScheduleType,
    TypeChangePolicy,
    WriteMode,
)
from dataroute.errors import PipelineConfigError
from dataroute.scheduler.evaluator import upcoming_run
from dataroute.secrets import db_then_env_resolver, resolve_connection
from dataroute.worker.executor import staging_table_name


def _config_row(session, tenant_id, cid, role):
    row = session.get(Connection, cid)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=400, detail=f"{role} connection not found")
    if role not in row.roles:
        raise HTTPException(status_code=400, detail=f"Connection '{row.name}' is not a {role}")
    return row


def _connectors(session, tenant_id, source_id, dest_id):
    sc = _config_row(session, tenant_id, source_id, "source")
    dc = _config_row(session, tenant_id, dest_id, "destination")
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


def _type_change(value) -> TypeChangePolicy:
    try:
        return TypeChangePolicy(value)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid value: {value!r} is not STOP or REBUILD")


_MAX_SCHEDULE_SECONDS = 366 * 24 * 3600


# Keys may be omitted (scheduler/evaluator.py owns the defaults) but not sent as null:
# defaults aren't validated, an explicit None is.
class _FixedIntervalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    interval_seconds: int = Field(default=None, gt=0, le=_MAX_SCHEDULE_SECONDS)


class _SlaDrivenConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sla_seconds: int = Field(default=None, gt=0, le=_MAX_SCHEDULE_SECONDS)
    min_interval_seconds: int = Field(default=None, gt=0, le=_MAX_SCHEDULE_SECONDS)


_SCHEDULE_CONFIGS = {
    ScheduleType.FIXED_INTERVAL: _FixedIntervalConfig,
    ScheduleType.SLA_DRIVEN: _SlaDrivenConfig,
}


def _check_read_config(read_strategy: ReadStrategy, read_config: dict | None) -> None:
    if read_strategy == ReadStrategy.INCREMENTAL and not (read_config or {}).get("cursor_column"):
        raise HTTPException(
            status_code=400,
            detail="read_config.cursor_column is required for INCREMENTAL pipelines",
        )


def _check_namespace(src, src_row, read_config: dict | None) -> None:
    if not read_config or "namespace" not in read_config:
        return
    namespace = read_config["namespace"]
    if not isinstance(namespace, str) or not namespace.strip():
        raise HTTPException(
            status_code=400, detail="read_config.namespace must be a non-empty string"
        )
    try:
        apply_namespace(src, src_row.config, namespace)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _check_read_options(src, read_config: dict | None) -> None:
    try:
        apply_read_options(src, read_config)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _check_target(dst, dst_row, target_config: dict | None) -> None:
    try:
        validate_target_config(dst, target_config)
        apply_namespace(dst, dst_row.config, (target_config or {}).get("namespace"))
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _check_target_names(dst, dst_row, target_config: dict | None, stream: str) -> None:
    namespace, table = effective_target(dst, dst_row.config, target_config, stream)
    try:
        check_name_lengths(dst, namespace, table)
        check_target_table(dst, table)
    except PipelineConfigError as exc:
        hint = ""
        if not (target_config or {}).get("table"):
            hint = " The source table's name is used by default: name the destination table."
        raise HTTPException(status_code=400, detail=f"{exc}{hint}")


def _target_label(namespace: str | None, table: str) -> str:
    return table if namespace is None else f"{namespace}.{table}"


def _others_writing(session, dst, dst_row, namespace, table, exclude_id=None) -> list[str]:
    # Pipelines of this tenant writing the same place in the database dst_row reaches, through
    # it or another connection to that database (named, then). A place is the effective
    # namespace and table, so a pipeline with no target_config (the connection's namespace, the
    # stream's name) is compared by what it actually writes.
    return [
        name if conn.id == dst_row.id else f"{name} (through {conn.name})"
        for pid, name, conn, *place in targets_on(session, dst, dst_row)
        if pid != exclude_id and tuple(place) == (namespace, table)
    ]


def _assert_target_free(session, dst, dst_row, target_config, stream) -> None:
    namespace, table = effective_target(dst, dst_row.config, target_config, stream)
    others = _others_writing(session, dst, dst_row, namespace, table)
    if others:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{_target_label(namespace, table)} is already written by: "
                f"{', '.join(others)}. Choose another table or {dst.namespace_label.lower() or 'namespace'}."
            ),
        )


def _assert_not_its_source(src, src_row, dst, dst_row, read_config, target_config, stream) -> None:
    # A pipeline may read and write one database, through one connection that is both or two
    # that reach it, and by default the target is the source's namespace and the stream's name:
    # the table it reads, which a run would alter and rewrite (under REPLACE, with only what it
    # just read).
    if src_row.id != dst_row.id and (
        database_of(dst, dst_row.config) is None
        or database_of(src, src_row.config) != database_of(dst, dst_row.config)
    ):
        return
    place = effective_target(dst, dst_row.config, target_config, stream)
    if effective_source(src, src_row.config, read_config, stream) == place:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{_target_label(*place)} is the table this pipeline reads. Choose another table "
                f"or {dst.namespace_label.lower() or 'namespace'}."
            ),
        )


_FIXED_READ = {"namespace": "namespace", "options": "file settings"}


def _kept_namespace(current: dict | None, new: dict | None, read_schema: dict | None = None) -> dict | None:
    # The namespace is part of where the pipeline reads, like its stream, which is also not
    # editable; so are the source's read options (a folder's file format), which decide its
    # columns, except those its read_schema marks x-editable (how new files are found). The edit
    # form sends read_config without the fixed ones, and replacing the config wholesale would drop
    # them and point the pipeline at the connection's default.
    editable = {
        k for k, prop in ((read_schema or {}).get("properties") or {}).items() if prop.get("x-editable")
    }
    kept = dict(new) if new is not None else None
    for key, what in _FIXED_READ.items():
        old = (current or {}).get(key)
        if key == "options" and new is not None and key in new and editable:
            old_fixed = {k: v for k, v in (old or {}).items() if k not in editable}
            new_fixed = {k: v for k, v in (new[key] or {}).items() if k not in editable}
            if new_fixed and new_fixed != old_fixed:
                raise HTTPException(
                    status_code=400, detail=f"The {what} of an existing pipeline cannot be changed"
                )
            changed = {k: v for k, v in (new[key] or {}).items() if k in editable}
            options = {**(old or {}), **changed}
            kept = {**(kept or {}), key: options} if options else {k: v for k, v in (kept or {}).items() if k != key}
            continue
        if new is not None and key in new and new[key] != old:
            raise HTTPException(
                status_code=400, detail=f"The {what} of an existing pipeline cannot be changed"
            )
        if old is not None:
            kept = {**(kept or {}), key: old}
    return kept


def _check_schedule_config(schedule_type: ScheduleType, config: dict | None) -> None:
    # The scheduler does arithmetic on these values for every tenant's pipelines in one
    # loop; an unvalidated string or null there stopped scheduling for everyone. Strict:
    # "3600" and true are rejected rather than coerced. Unknown keys are rejected so a typo
    # can't silently fall back to a default.
    model = _SCHEDULE_CONFIGS.get(schedule_type)
    if model is None:
        if config:
            raise HTTPException(
                status_code=400,
                detail=f"schedule_config must be empty for {schedule_type.value} pipelines",
            )
        return
    try:
        model.model_validate(config or {})
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'value'}: {e['msg']}" for e in exc.errors()
        )
        raise HTTPException(
            status_code=400,
            detail=f"Invalid schedule_config for {schedule_type.value}: {problems}",
        )


def _latest_runs(session, pipeline_ids) -> dict:
    ranked = (
        select(
            PipelineRun,
            func.row_number()
            .over(
                partition_by=PipelineRun.pipeline_id,
                order_by=(PipelineRun.queued_at.desc(), PipelineRun.id.desc()),
            )
            .label("rank"),
        )
        .where(PipelineRun.pipeline_id.in_(list(pipeline_ids)))
        .subquery()
    )
    latest = aliased(PipelineRun, ranked)
    rows = session.scalars(select(latest).where(ranked.c.rank == 1))
    return {r.pipeline_id: r for r in rows}


def _run_summary(r) -> dict | None:
    if r is None:
        return None
    return {
        "id": str(r.id),
        "status": r.status.value,
        "queued_at": r.queued_at.isoformat() if r.queued_at else None,
        "completed_at": r.completed_at.isoformat() if r.completed_at else None,
    }


def _next_run(p, last_run) -> dict | None:
    plan = upcoming_run(p, last_run)
    if plan is None:
        return None
    return {"at": plan.at.isoformat(), "attempt": plan.attempt, "kind": plan.kind}


def _places(session, pipelines) -> dict:
    # Where each pipeline reads and writes, as the executor works it out (effective_source and
    # effective_target), and the connector at each end, so the UI shows them and never
    # re-derives them. One query for all the source connections and one for all the destinations.
    registry = get_registry()

    def rows(model, ids):
        return {r.id: r for r in session.scalars(select(model).where(model.id.in_(ids)))}

    sources = rows(Connection, {p.source_config_id for p in pipelines})
    dests = rows(Connection, {p.destination_config_id for p in pipelines})
    out = {}
    for p in pipelines:
        try:
            row = sources[p.source_config_id]
            source = registry.get_source(row.connector)
            reads = (*effective_source(source, row.config, p.read_config, p.stream), source.namespace_separator)
        except Exception:
            # A connector that is no longer installed can't say; the table is still the stream's.
            reads = (None, p.stream, ".")
        try:
            row = dests[p.destination_config_id]
            destination = registry.get_destination(row.connector)
            writes = (
                *effective_target(destination, row.config, p.target_config, p.stream),
                destination.namespace_separator,
            )
        except Exception:
            writes = (None, (p.target_config or {}).get("table") or p.stream, ".")
        out[p.id] = (
            {"namespace": reads[0], "table": reads[1], "separator": reads[2]},
            {"namespace": writes[0], "table": writes[1], "separator": writes[2]},
            getattr(sources.get(p.source_config_id), "connector", None),
            getattr(dests.get(p.destination_config_id), "connector", None),
        )
    return out


def _one(session, p) -> dict:
    return _serialize(p, _latest_runs(session, [p.id]).get(p.id), *_places(session, [p])[p.id])


def _serialize(
    p, last_run=None, reads_from=None, writes_to=None, source_connector=None, destination_connector=None
) -> dict:
    return {
        "id": str(p.id),
        "name": p.name,
        "description": p.description,
        "source_connection_id": str(p.source_config_id),
        "destination_connection_id": str(p.destination_config_id),
        "source_connector": source_connector,
        "destination_connector": destination_connector,
        "stream": p.stream,
        "read_strategy": p.read_strategy.value,
        "write_mode": p.write_mode.value,
        "delete_strategy": p.delete_strategy.value,
        "primary_key_columns": p.primary_key_columns,
        "read_config": p.read_config,
        "target_config": p.target_config,
        "schedule_type": p.schedule_type.value,
        "schedule_config": p.schedule_config,
        "run_timeout_seconds": p.run_timeout_seconds,
        "max_rows_per_run": p.max_rows_per_run,
        "backfill": p.backfill,
        "type_change": p.type_change.value,
        "columns_not_in_source": p.columns_not_in_source or [],
        "status": p.status.value,
        "last_run": _run_summary(last_run),
        "next_run": _next_run(p, last_run),
        "reads_from": reads_from,
        "writes_to": writes_to,
        "restart": p.restart_from,
    }


def validate_pipeline(session, fernet, tenant_id, payload) -> dict:
    src, dst = _connectors(
        session, tenant_id, payload.source_connection_id, payload.destination_connection_id
    )
    read_strategy, write_mode, delete_strategy, *schedule_type = _enums(
        payload.read_strategy, payload.write_mode, payload.delete_strategy, payload.schedule_type
    )
    spec = SimpleNamespace(
        read_strategy=read_strategy,
        write_mode=write_mode,
        delete_strategy=delete_strategy,
        primary_key_columns=payload.primary_key_columns,
        max_rows_per_run=payload.max_rows_per_run,
        read_config=payload.read_config,
    )
    try:
        validate_capabilities(spec, src, dst)
        validate_row_cap(spec, src)
    except PipelineConfigError as exc:
        return {"valid": False, "errors": [str(exc)]}
    src_row = _config_row(session, tenant_id, payload.source_connection_id, "source")
    try:
        # Every check create makes on what was sent, so pre-flight never passes a body create refuses.
        _check_read_config(read_strategy, payload.read_config)
        _check_namespace(src, src_row, payload.read_config)
        _check_read_options(src, payload.read_config)
        if schedule_type:
            _check_schedule_config(schedule_type[0], payload.schedule_config)
        elif payload.schedule_config:
            raise HTTPException(status_code=400, detail="schedule_config needs its schedule_type")
    except HTTPException as exc:
        return {"valid": False, "errors": [exc.detail]}
    dst_row = _config_row(session, tenant_id, payload.destination_connection_id, "destination")
    target_config = payload.target_config or None
    try:
        _check_target(dst, dst_row, target_config)
        if payload.stream:
            _check_target_names(dst, dst_row, target_config, payload.stream)
            _assert_not_its_source(
                src, src_row, dst, dst_row, payload.read_config, target_config, payload.stream
            )
            _assert_target_free(session, dst, dst_row, target_config, payload.stream)
    except HTTPException as exc:
        return {"valid": False, "errors": [exc.detail]}
    if payload.stream:
        problem = _source_stream_problem(session, fernet, tenant_id, payload, spec)
        if problem:
            return {"valid": False, "errors": [problem]}
        problem = _destination_problem(session, fernet, dst, dst_row, target_config, payload.stream)
        if problem:
            return {"valid": False, "errors": [problem]}
    return {"valid": True, "errors": []}


def _destination_problem(session, fernet, dst, dst_row, target_config, stream) -> str | None:
    if dst.namespace_key is None or not dst.namespace_creatable:
        return None
    namespace, _ = effective_target(dst, dst_row.config, target_config, stream)
    conn = None
    try:
        conn = _connected_destination(session, fernet, dst_row, namespace=(target_config or {}).get("namespace"))
        if namespace not in conn.list_namespaces():
            return (
                f"{dst.namespace_label} '{namespace}' does not exist on the destination (or the "
                "login cannot see it). Create it in the destination step."
            )
    except Exception as exc:
        return f"Could not check the destination: {exc}"
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return None


def _source_stream_problem(session, fernet, tenant_id, payload, spec) -> str | None:
    row = _config_row(session, tenant_id, payload.source_connection_id, "source")
    pipeline = SimpleNamespace(**{**vars(spec), "stream": payload.stream, "read_config": payload.read_config})
    src = None
    try:
        src = _connected_source(
            session, fernet, row, (payload.read_config or {}).get("namespace"), payload.read_config
        )
        # The wizard's check, against the same sample its columns came from.
        src.discovery_mode = DiscoveryMode.SAMPLE
        validate_source_stream(pipeline, src, src.discover(payload.stream))
    except PipelineConfigError as exc:
        return str(exc)
    except Exception as exc:
        return f"Could not check the source: {exc}"
    finally:
        if src is not None:
            try:
                src.close()
            except Exception:
                pass
    return None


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
        max_rows_per_run=payload.max_rows_per_run,
        read_config=payload.read_config,
    )
    try:
        validate_capabilities(spec, src, dst)
        validate_row_cap(spec, src)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not payload.stream.strip():
        raise HTTPException(status_code=400, detail="stream is required")
    _check_read_config(read_strategy, payload.read_config)
    src_row = _config_row(session, tenant_id, payload.source_connection_id, "source")
    _check_namespace(src, src_row, payload.read_config)
    _check_read_options(src, payload.read_config)
    _check_schedule_config(schedule_type, payload.schedule_config)
    dst_row = _config_row(session, tenant_id, payload.destination_connection_id, "destination")
    target_config = payload.target_config or None
    _check_target(dst, dst_row, target_config)
    _check_target_names(dst, dst_row, target_config, payload.stream)
    _assert_not_its_source(src, src_row, dst, dst_row, payload.read_config, target_config, payload.stream)
    _assert_target_free(session, dst, dst_row, target_config, payload.stream)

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
        target_config=target_config,
        write_mode=write_mode,
        delete_strategy=delete_strategy,
        type_change=_type_change(payload.type_change),
        schedule_type=schedule_type,
        schedule_config=payload.schedule_config,
        run_timeout_seconds=payload.run_timeout_seconds,
        max_rows_per_run=payload.max_rows_per_run,
        status=PipelineStatus.ACTIVE,
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="A pipeline with this name already exists")
    session.refresh(row)
    return _one(session, row)


def list_pipelines(session, tenant_id) -> list[dict]:
    rows = session.scalars(select(Pipeline).where(Pipeline.tenant_id == tenant_id)).all()
    latest = _latest_runs(session, [p.id for p in rows])
    places = _places(session, rows)
    return [_serialize(p, latest.get(p.id), *places[p.id]) for p in rows]


def get_pipeline(session, tenant_id, pipeline_id) -> dict:
    row = session.get(Pipeline, pipeline_id)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    return _one(session, row)


_BEHAVIOR_FIELDS = (
    "read_strategy",
    "write_mode",
    "delete_strategy",
    "primary_key_columns",
    "read_config",
    "type_change",
)


def update_pipeline(session, actor, pipeline_id, payload) -> dict:
    tenant_id = actor.tenant_id
    row = session.get(Pipeline, pipeline_id)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Pipeline not found")

    patch = payload.model_dump(exclude_unset=True)
    merged = {f: patch.get(f, getattr(row, f)) for f in _BEHAVIOR_FIELDS}
    src, dst = _connectors(session, tenant_id, row.source_config_id, row.destination_config_id)
    merged["read_config"] = _kept_namespace(row.read_config, merged["read_config"], src.read_schema)
    if (merged["read_config"] or {}).get("options") != (row.read_config or {}).get("options"):
        _check_read_options(src, merged["read_config"])

    read_strategy, write_mode, delete_strategy, schedule_type = _enums(
        merged["read_strategy"],
        merged["write_mode"],
        merged["delete_strategy"],
        patch.get("schedule_type", row.schedule_type),
    )
    type_change = _type_change(merged["type_change"])

    # The executor has already read config for an in-flight run, so a behavior change
    # would only surface on the next one. Compare merged-vs-current so a no-op patch
    # (or a name/schedule edit) is never blocked.
    changed_behavior = (
        read_strategy != row.read_strategy
        or write_mode != row.write_mode
        or delete_strategy != row.delete_strategy
        or merged["primary_key_columns"] != row.primary_key_columns
        or merged["read_config"] != row.read_config
        or type_change != row.type_change
    )
    if changed_behavior:
        # A behavior edit re-reads the source through its connection (the wizard's checks), so
        # it needs access to both; a rename or a schedule change doesn't.
        require_use(session, actor, row.source_config_id)
        require_use(session, actor, row.destination_config_id)
        active = session.scalar(
            select(PipelineRun.id).where(
                PipelineRun.pipeline_id == pipeline_id,
                PipelineRun.status.in_(list(ACTIVE_RUN_STATUSES)),
            )
        )
        if active is not None:
            raise HTTPException(
                status_code=409,
                detail="Cannot change pipeline behavior while a run is in progress",
            )
    # A pending restart from a past run is a watermark on one cursor column of an incremental
    # read; under another, every run would end CONFIG_ERROR until the restart was canceled.
    restart = row.restart_from
    if restart is not None and restart.get("from") == "run" and (
        read_strategy != ReadStrategy.INCREMENTAL
        or (merged["read_config"] or {}).get("cursor_column") != restart.get("cursor_column")
    ):
        raise HTTPException(
            status_code=409,
            detail=f"This pipeline is set to restart from a past run's {restart.get('cursor_column')!r} "
            "watermark. Cancel the restart before changing its read strategy or cursor column.",
        )

    spec = SimpleNamespace(
        read_strategy=read_strategy,
        write_mode=write_mode,
        delete_strategy=delete_strategy,
        primary_key_columns=merged["primary_key_columns"],
        # A strategy edit away from INCREMENTAL with a cap still set is refused, as a cap set
        # on another strategy is.
        max_rows_per_run=patch.get("max_rows_per_run", row.max_rows_per_run),
        read_config=merged["read_config"],
    )
    try:
        validate_capabilities(spec, src, dst)
        validate_row_cap(spec, src)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    _check_schedule_config(schedule_type, patch.get("schedule_config", row.schedule_config))

    _check_read_config(read_strategy, merged["read_config"])

    row.read_strategy = read_strategy
    row.write_mode = write_mode
    row.delete_strategy = delete_strategy
    row.schedule_type = schedule_type
    row.primary_key_columns = merged["primary_key_columns"]
    row.read_config = merged["read_config"]
    row.type_change = type_change
    if "name" in patch:
        row.name = patch["name"]
    if "description" in patch:
        row.description = patch["description"]
    if "schedule_config" in patch:
        row.schedule_config = patch["schedule_config"]
    # Like the schedule, not a behavior change: a run already under way keeps the limit it
    # started with, so it needs no "run in progress" check.
    if "run_timeout_seconds" in patch:
        row.run_timeout_seconds = patch["run_timeout_seconds"]
    # Not a behavior change either: a run under way keeps the cap it started with, and the next
    # one carries on from where it stopped, or from its watermark when the cap is gone.
    if "max_rows_per_run" in patch:
        row.max_rows_per_run = patch["max_rows_per_run"]

    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="A pipeline with this name already exists")
    session.refresh(row)
    return _one(session, row)


_ACTIVE, _PAUSED, _DISABLED = PipelineStatus.ACTIVE, PipelineStatus.PAUSED, PipelineStatus.DISABLED
# action -> (statuses it may start from, resulting status). Disabled is a hard stop that only
# enable lifts: pause/resume from DISABLED used to land on PAUSED/ACTIVE, and PAUSED allows
# manual runs again.
_TRANSITIONS = {
    "pause": ({_ACTIVE, _PAUSED}, _PAUSED),
    "resume": ({_ACTIVE, _PAUSED}, _ACTIVE),
    "disable": ({_ACTIVE, _PAUSED, _DISABLED}, _DISABLED),
    "enable": ({_ACTIVE, _DISABLED}, _ACTIVE),
}


def set_status(session, tenant_id, pipeline_id, action: str) -> dict:
    # Locked like trigger_run: a delete holds the row from its last check to its commit, so
    # a status change made in that window waits and then finds the pipeline gone.
    row = session.get(Pipeline, pipeline_id, with_for_update=True)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    allowed_from, status = _TRANSITIONS[action]
    if row.status not in allowed_from:
        raise HTTPException(
            status_code=409, detail=f"Cannot {action} a {row.status.value.lower()} pipeline"
        )
    row.status = status
    session.commit()
    session.refresh(row)
    return _one(session, row)


def _connected_destination(session, fernet, dest_row, namespace=None):
    dest = get_registry().get_destination(dest_row.connector)
    resolved = resolve_connection(
        dest_row.config, dest_row.cloud_credential_id, db_then_env_resolver(session, fernet), session,
        connector=dest, tenant_id=dest_row.tenant_id,
    )
    dest.connect(apply_namespace(dest, resolved, namespace))
    return dest


def _connected_source(session, fernet, src_row, namespace=None, read_config=None):
    src = get_registry().get_source(src_row.connector)
    apply_read_options(src, read_config)
    resolved = resolve_connection(
        src_row.config, src_row.cloud_credential_id, db_then_env_resolver(session, fernet), session,
        connector=src, tenant_id=src_row.tenant_id,
    )
    src.connect(apply_namespace(src, resolved, namespace))
    return src


def _assert_no_active_run(session, pipeline_id) -> None:
    active = session.scalars(
        select(PipelineRun.id)
        .where(PipelineRun.pipeline_id == pipeline_id)
        .where(PipelineRun.status.in_(ACTIVE_RUN_STATUSES))
        .limit(1)
    ).first()
    if active is not None:
        raise HTTPException(status_code=409, detail="Pipeline has a run in progress")


def _assert_table_not_shared(session, row, dst, dst_row, namespace, table) -> None:
    # Tenant-scoped by necessity: another tenant's connection could point at the same
    # physical table and would be invisible here. The typed confirmation guards that.
    others = _others_writing(session, dst, dst_row, namespace, table, exclude_id=row.id)
    if others:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Destination table {_target_label(namespace, table)} is also used by: "
                f"{', '.join(others)}. Delete or repoint them before dropping the table."
            ),
        )


def _cleanup_slots(session, fernet, row) -> list[str]:
    # Runs after the row is deleted, so the surviving CDC pipelines are exactly the slots
    # worth keeping and this pipeline's own slot is reclaimed. Every tenant's pipelines,
    # like the worker's cleanup: slots live per source database, which tenants can share,
    # and a tenant-scoped list dropped the others' slots between their runs.
    src = None
    try:
        src_row = session.get(Connection, row.source_config_id)
        src = _connected_source(session, fernet, src_row)
        hexes = [
            pid.hex
            for pid in session.scalars(
                select(Pipeline.id).where(Pipeline.read_strategy == ReadStrategy.CDC)
            ).all()
        ]
        src.cleanup_stale_slots(hexes)
        return []
    except Exception as exc:
        return [f"Replication slot for {row.name} could not be dropped: {exc}"]
    finally:
        if src is not None:
            try:
                src.close()
            except Exception:
                pass


def _restore_status(session, pipeline_id, original_status) -> None:
    # Conditional, so a status another request set meanwhile is not overwritten.
    session.rollback()
    session.execute(
        sa_update(Pipeline)
        .where(Pipeline.id == pipeline_id, Pipeline.status == PipelineStatus.DISABLED)
        .values(status=original_status)
        .execution_options(synchronize_session=False)
    )
    session.commit()


def _lock_and_recheck(session, pipeline_id) -> None:
    # The last checks run under a row lock that _delete_rows' commit releases, and set_status
    # and trigger_run take the same lock: an `enable` or a Run now arriving after this point
    # waits, then finds the pipeline gone. Checked earlier, in a transaction of their own,
    # they left a window in which a request could reopen a pipeline about to be deleted.
    session.expire_all()
    locked = session.get(Pipeline, pipeline_id, with_for_update=True, populate_existing=True)
    if locked is None:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    if locked.status != PipelineStatus.DISABLED:
        raise HTTPException(
            status_code=409, detail="The pipeline was changed while it was being deleted."
        )
    # A run claimed just before the disable can still be starting; deleting its rows under a
    # live worker would let it recreate what was just dropped.
    _assert_no_active_run(session, pipeline_id)


def delete_pipeline(session, fernet, tenant_id, pipeline_id, drop_destination_table=False):
    row = session.get(Pipeline, pipeline_id)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="Pipeline not found")

    # Disable first, committed: the scheduler, retries and Run now all refuse a non-ACTIVE
    # pipeline, so no run can be queued while the destination is cleaned up. A run that
    # started in that window used to recreate the table this delete had just dropped.
    original_status = row.status
    # Read now: after the commits below the instance is expired, and if another request has
    # deleted the row meanwhile, touching it in an error handler raises over the real error.
    pid = row.id
    row.status = PipelineStatus.DISABLED
    session.commit()

    staging = staging_table_name(row.id)
    is_cdc = row.read_strategy == ReadStrategy.CDC
    dest = None
    warnings: list[str] = []
    try:
        _assert_no_active_run(session, row.id)
        dest_row = session.get(Connection, row.destination_config_id)
        try:
            dst_cls = get_registry().get_destination(dest_row.connector)
        except KeyError:
            # A connector that is no longer registered must not make the pipeline undeletable:
            # the connect below fails as it always did, and only a requested drop turns that
            # into an error.
            dst_cls = None
        # Where it wrote, not the stream's name: the pipeline may have its own table and namespace.
        namespace, table = (
            (None, row.stream)
            if dst_cls is None
            else effective_target(dst_cls, dest_row.config, row.target_config, row.stream)
        )
        if drop_destination_table and dst_cls is not None:
            _assert_table_not_shared(session, row, dst_cls, dest_row, namespace, table)
        try:
            dest = _connected_destination(
                session, fernet, dest_row, namespace=(row.target_config or {}).get("namespace")
            )
            if drop_destination_table:
                # Fatal: the pipeline is the only record of which table needed cleanup, so
                # it must survive a failed drop.
                dest.drop_final_table(table)
        except Exception as exc:
            if drop_destination_table:
                raise HTTPException(
                    status_code=502, detail=f"Could not drop destination table {table}: {exc}"
                )
            warnings.append(f"Could not reach the destination to clean up {staging}: {exc}")
        if dest is not None:
            try:
                dest.drop_staging_table(staging)
            except Exception as exc:
                warnings.append(f"Staging table {staging} could not be dropped: {exc}")
    except Exception:
        # Any failure, not only an HTTPException: the pipeline was already committed as
        # DISABLED and nothing was deleted.
        _restore_status(session, pid, original_status)
        raise
    finally:
        if dest is not None:
            try:
                dest.close()
            except Exception:
                pass

    try:
        _lock_and_recheck(session, pid)
        _delete_rows(session, row)
    except Exception:
        _restore_status(session, pid, original_status)
        raise

    if is_cdc:
        warnings.extend(_cleanup_slots(session, fernet, row))
    return warnings


# Children are removed explicitly rather than by ON DELETE CASCADE: SQLite does not enforce
# foreign keys without PRAGMA foreign_keys=ON, so a DB-level cascade would go unexercised by
# the control-plane tests.
def _delete_rows(session, row) -> None:
    # A subquery, not a list of ids: one bound parameter per run is slow for a long history
    # and fails past the driver's parameter limit.
    session.execute(
        sa_delete(RunClaim).where(
            RunClaim.run_id.in_(select(PipelineRun.id).where(PipelineRun.pipeline_id == row.id))
        )
    )
    session.execute(sa_delete(PipelineRun).where(PipelineRun.pipeline_id == row.id))
    session.delete(row)
    session.commit()
