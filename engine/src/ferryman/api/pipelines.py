import logging
import re
import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from functools import cache
from types import SimpleNamespace
from typing import Literal, cast
from zoneinfo import available_timezones

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import delete as sa_delete
from sqlalchemy import exists, select
from sqlalchemy import update as sa_update
from sqlalchemy.orm import Session

from ferryman import data_loss, jobs
from ferryman.api import connection_access as access
from ferryman.api.lookup import conflict, get_in_tenant
from ferryman.api.places import assert_not_its_source, lock_database, others_writing, target_label
from ferryman.api.principal import Principal
from ferryman.api.queued import cancel_queued
from ferryman.api.schemas import COLUMN_NAME, PipelineCreate, PipelineUpdate, PipelineValidateRequest
from ferryman.connection_state import disabled_reason, holders
from ferryman.connectors.base import BaseSource, close_quietly
from ferryman.connectors.registry import get_registry
from ferryman.connectors.validation import (
    accepted_key,
    apply_namespace,
    check_column_names,
    check_name_lengths,
    check_target_table,
    checked_read_options,
    chosen_columns,
    chosen_columns_problem,
    effective_source,
    effective_target,
    make_destination,
    make_source,
    validate_capabilities,
    validate_chosen_columns,
    validate_key_acceptance,
    validate_row_cap,
    validate_source_stream,
    validate_target_config,
)
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.pipeline_slot import PipelineSlot
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.models.schema_change import SchemaChangeEvent
from ferryman.db.session import database_now
from ferryman.enums import (
    ACTIVE_RUN_STATUSES,
    CancelCause,
    ConnectionStatus,
    DeleteStrategy,
    DiscoveryMode,
    PipelineStatus,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    TypeChangePolicy,
    UnverifiedKey,
    WriteMode,
)
from ferryman.errors import PipelineConfigError
from ferryman.latest import latest_of_each
from ferryman.permissions import PIPELINES_CREATE, PIPELINES_OVERRIDE_KEY, PIPELINES_UPDATE
from ferryman.run_limits import holding
from ferryman.scheduler.evaluator import upcoming_run
from ferryman.scheduler.times import same_schedule
from ferryman.secrets import Keys, resolve_stored
from ferryman.slots import unused_slots
from ferryman.utc import iso
from ferryman.worker.executor import staging_table_name

log = logging.getLogger(__name__)


def _config_row(db: Session, tenant_id: uuid.UUID, cid, role):
    row = db.get(Connection, cid)
    if row is None or row.tenant_id != tenant_id:
        raise HTTPException(status_code=400, detail=f"{role} connection not found")
    if role not in row.roles:
        raise HTTPException(status_code=400, detail=f"Connection '{row.name}' is not a {role}")
    return row


def _refuse_disabled(*rows) -> None:
    # A disabled connection takes no new pipeline (#484); a paused one does, and it waits.
    for row in rows:
        if row.status == ConnectionStatus.DISABLED:
            raise HTTPException(status_code=409, detail=disabled_reason(row))


def _connectors(db: Session, tenant_id: uuid.UUID, source_id, dest_id):
    sc = _config_row(db, tenant_id, source_id, "source")
    dc = _config_row(db, tenant_id, dest_id, "destination")
    registry = get_registry()
    # Their classes, for what each declares: a connector is made once its settings are checked
    # (_check_target, _connected_source).
    try:
        src = registry.source_type(sc.connector)
    except KeyError:
        raise HTTPException(status_code=400, detail=f"Unknown source connector: {sc.connector}")
    try:
        dst = registry.destination_type(dc.connector)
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


def _lineage(columns) -> list[str] | None:
    # Stored once each, in one order, and NULL for none: an edit that sends the same choice in
    # another order changes nothing.
    return sorted(set(columns or [])) or None


def _type_change(value) -> TypeChangePolicy:
    try:
        return TypeChangePolicy(value)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid value: {value!r} is not STOP or REBUILD")


_MAX_SCHEDULE_SECONDS = 366 * 24 * 3600
# Below the scheduler's tick an interval meant a run on every tick, back to back, for as long as
# the pipeline was active (#516). A minute is also the SPA's floor (web/src/lib/schedule.ts:toSeconds).
MIN_INTERVAL_SECONDS = 60


# Keys may be omitted (scheduler/evaluator.py owns the defaults) but not sent as null:
# defaults aren't validated, an explicit None is.
class _FixedIntervalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    interval_seconds: int = Field(default=cast(int, None), gt=0, le=_MAX_SCHEDULE_SECONDS)


class _SlaDrivenConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sla_seconds: int = Field(default=cast(int, None), gt=0, le=_MAX_SCHEDULE_SECONDS)
    min_interval_seconds: int = Field(default=cast(int, None), gt=0, le=_MAX_SCHEDULE_SECONDS)


@cache
def _time_zones() -> frozenset[str]:
    return frozenset(available_timezones())


# [0-9], never \d: in a str pattern that is any Unicode digit, and "02:3٠" (an Arabic-Indic zero)
# passed as a second 02:30 the SPA then refused to save.
_TIME = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
# One an hour, were they spread evenly; web/src/lib/schedule.ts:MAX_TIMES is the SPA's.
MAX_TIMES = 24


# Times of day and days of the week as fields, never an expression (scheduler/times.py reads
# them). Its times and time zone have no default: a schedule without them says nothing.
class _TimeOfDayConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    times: list[str] = Field(min_length=1, max_length=MAX_TIMES)
    time_zone: str = Field(max_length=64)
    days: list[Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]] = Field(
        default=cast(list, None), min_length=1, max_length=7
    )

    @field_validator("times")
    @classmethod
    def _times(cls, value: list[str]) -> list[str]:
        if not all(_TIME.fullmatch(at) for at in value):
            raise ValueError("each time must be HH:MM on a 24-hour clock, such as 02:00 or 14:30")
        if len(set(value)) != len(value):
            raise ValueError("a time is listed twice")
        return value

    @field_validator("time_zone")
    @classmethod
    def _time_zone(cls, value: str) -> str:
        if value not in _time_zones():
            raise ValueError("not a time zone name, such as America/Chicago or UTC")
        return value

    @field_validator("days")
    @classmethod
    def _days(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("a day is listed twice")
        return value


_FLOORED = ("interval_seconds", "min_interval_seconds")

_SCHEDULE_CONFIGS: dict[ScheduleType, type[BaseModel]] = {
    ScheduleType.FIXED_INTERVAL: _FixedIntervalConfig,
    ScheduleType.SLA_DRIVEN: _SlaDrivenConfig,
    ScheduleType.TIME_OF_DAY: _TimeOfDayConfig,
}


def _check_read_config(read_strategy: ReadStrategy, read_config: dict | None, primary_key: list[str]) -> None:
    cursor = (read_config or {}).get("cursor_column")
    if read_strategy == ReadStrategy.INCREMENTAL and not cursor:
        raise HTTPException(
            status_code=400,
            detail="read_config.cursor_column is required for INCREMENTAL pipelines",
        )
    if cursor:
        try:
            COLUMN_NAME.validate_python(cursor, strict=True)
        except ValidationError:
            raise HTTPException(status_code=400, detail="read_config.cursor_column must be a column's name")
    try:
        validate_chosen_columns(read_config, read_strategy, primary_key)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _check_namespace(src, src_row: Connection, read_config: dict | None) -> None:
    if not read_config or "namespace" not in read_config:
        return
    namespace = read_config["namespace"]
    if not isinstance(namespace, str) or not namespace.strip():
        raise HTTPException(status_code=400, detail="read_config.namespace must be a non-empty string")
    try:
        apply_namespace(src, src_row.config, namespace)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _check_read_options(src, read_config: dict | None) -> None:
    try:
        checked_read_options(src, read_config)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _check_target(dst_row: Connection, target_config: dict | None, writes=None):
    # The destination as the pipeline would write with it, made with its target settings once
    # they are checked. writes: what says which of Ferryman's own columns it writes (#451).
    try:
        dst = make_destination(get_registry(), dst_row.connector, target_config, writes)
        apply_namespace(dst, dst_row.config, (target_config or {}).get("namespace"))
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return dst


def _check_target_names(dst, dst_row: Connection, target_config: dict | None, stream: str) -> None:
    namespace, table = effective_target(dst, dst_row.config, target_config, stream)
    try:
        check_name_lengths(dst, namespace, table)
        check_target_table(dst, table)
    except PipelineConfigError as exc:
        hint = ""
        if not (target_config or {}).get("table"):
            hint = " The source table's name is used by default: name the destination table."
        raise HTTPException(status_code=400, detail=f"{exc}{hint}")


def _assert_target_free(db: Session, dst, dst_row: Connection, target_config, stream: str, exclude_id=None) -> None:
    namespace, table = effective_target(dst, dst_row.config, target_config, stream)
    others = others_writing(db, dst, dst_row, namespace, table, exclude_id)
    if others:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{target_label(namespace, table)} is already written by: "
                f"{', '.join(others)}. Choose another table or {dst.namespace_label.lower() or 'namespace'}."
            ),
        )


_FIXED_READ = {"namespace": "namespace", "options": "file settings"}


def _kept_namespace(current: dict | None, new: dict | None, read_schema: dict | None = None) -> dict | None:
    # The namespace is part of where the pipeline reads, like its stream, which is also not
    # editable; so are the source's read options (a folder's file format), which decide its
    # columns, except those its read_schema marks x-editable (how new files are found). The edit
    # form sends read_config without the fixed ones, and replacing the config wholesale would drop
    # them and point the pipeline at the connection's default.
    editable = {k for k, prop in ((read_schema or {}).get("properties") or {}).items() if prop.get("x-editable")}
    kept = dict(new) if new is not None else None
    for key, what in _FIXED_READ.items():
        old = (current or {}).get(key)
        if key == "options" and new is not None and key in new and editable:
            old_fixed = {k: v for k, v in (old or {}).items() if k not in editable}
            new_fixed = {k: v for k, v in (new[key] or {}).items() if k not in editable}
            if new_fixed and new_fixed != old_fixed:
                raise HTTPException(status_code=400, detail=f"The {what} of an existing pipeline cannot be changed")
            changed = {k: v for k, v in (new[key] or {}).items() if k in editable}
            options = {**(old or {}), **changed}
            kept = {**(kept or {}), key: options} if options else {k: v for k, v in (kept or {}).items() if k != key}
            continue
        if new is not None and key in new and new[key] != old:
            raise HTTPException(status_code=400, detail=f"The {what} of an existing pipeline cannot be changed")
        if old is not None:
            kept = {**(kept or {}), key: old}
    return kept


_FIXED_ROUTE = {
    "source_connection_id": "source connection",
    "destination_connection_id": "destination connection",
    "stream": "stream",
    "target_config": "target",
}


def _editable_target(target_schema: dict | None) -> set[str]:
    # The target settings an existing pipeline may change: those its destination's target_schema
    # marks x-editable (SQL Server's lock), which decide neither where it writes nor a name.
    return {k for k, prop in ((target_schema or {}).get("properties") or {}).items() if prop.get("x-editable")}


def _kept_target(dst, current: dict | None, patch: dict) -> dict | None:
    # The target as an edit leaves it: what is stored, with the x-editable settings the edit sent,
    # checked as a create's are. Everything else in it is fixed (_refuse_a_moved_route).
    editable = _editable_target(dst.target_schema)
    changed = {k: v for k, v in (patch.get("target_config") or {}).items() if k in editable}
    if not changed or all(k in (current or {}) and (current or {})[k] == v for k, v in changed.items()):
        return current
    target = {**(current or {}), **changed}
    try:
        validate_target_config(dst, target)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return target


def _refuse_a_moved_route(row: Pipeline, patch: dict, editable_target: set[str]) -> None:
    # Sent as it is stored, a route field is no change and passes, so a client may send a
    # pipeline back whole. The stored target has the destination's defaults filled in, so the
    # target sent is compared key by key, but for the settings an edit may change (_kept_target).
    stored = {
        "source_connection_id": row.source_config_id,
        "destination_connection_id": row.destination_config_id,
        "stream": row.stream,
    }
    for field, what in _FIXED_ROUTE.items():
        if field not in patch:
            continue
        if field == "target_config":
            target = row.target_config or {}
            same = all(
                key in target and target[key] == value
                for key, value in (patch[field] or {}).items()
                if key not in editable_target
            )
        else:
            same = patch[field] == stored[field]
        if not same:
            raise HTTPException(status_code=400, detail=f"The {what} of an existing pipeline cannot be changed")


def _kept_schedule(row: Pipeline | None) -> dict | None:
    return row.schedule_config if row is not None else None


def _check_schedule_config(schedule_type: ScheduleType, config: dict | None, kept: dict | None = None) -> None:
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
        problems = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'value'}: {e['msg']}" for e in exc.errors())
        raise HTTPException(
            status_code=400,
            detail=f"Invalid schedule_config for {schedule_type.value}: {problems}",
        )
    # `kept`: the schedule an existing pipeline has. An interval it was saved with under the
    # floor stays as it is, key by key, so the pipeline keeps running and its other edits pass
    # (the edit form sends the whole schedule back, defaults filled in); a changed one meets it.
    sent = config or {}
    short = [
        key
        for key in _FLOORED
        if key in sent and sent[key] < MIN_INTERVAL_SECONDS and sent[key] != (kept or {}).get(key)
    ]
    if short:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Invalid schedule_config for {schedule_type.value}: "
                f"{', '.join(short)}: must be at least {MIN_INTERVAL_SECONDS} seconds"
            ),
        )


# The longest wait before a retry: past a day, a failure would sit unretried and unreported.
_LAST_RETRY_WAIT_MAX = 86_400


def _check_retries(max_retries: int, delay: int) -> None:
    # The wait doubles with each attempt (scheduler.evaluator.upcoming_run), so the last retry
    # waits delay * 2^(max_retries - 1).
    if max_retries == 0:
        return
    last = delay * 2 ** (max_retries - 1)
    if last > _LAST_RETRY_WAIT_MAX:
        raise HTTPException(
            status_code=400,
            detail=f"With {max_retries} retries and {delay} s before the first, the last retry "
            f"would wait {last} s: at most {_LAST_RETRY_WAIT_MAX} s (24 hours) is allowed. "
            "Retry fewer times or sooner.",
        )


def _latest_runs(db: Session, pipeline_ids: Iterable[uuid.UUID]) -> dict:
    # One index probe per pipeline (ix_pipeline_runs_pipeline_queued), as the scheduler and
    # retention read it. Ranking every run of every pipeline read the whole run history on each
    # call, and the Pipelines page polls this (#273).
    newest = latest_of_each(PipelineRun, PipelineRun.pipeline_id, Pipeline)
    rows = db.scalars(
        select(PipelineRun).where(PipelineRun.id.in_(select(newest).where(Pipeline.id.in_(list(pipeline_ids)))))
    )
    return {r.pipeline_id: r for r in rows}


def _run_summary(r) -> dict | None:
    if r is None:
        return None
    return {
        "id": str(r.id),
        "status": r.status.value,
        "queued_at": iso(r.queued_at),
        "completed_at": iso(r.completed_at),
    }


def _next_run(p, last_run) -> dict | None:
    plan = upcoming_run(p, last_run)
    if plan is None:
        return None
    return {"at": plan.at.isoformat(), "attempt": plan.attempt, "kind": plan.kind}


def _places(db: Session, pipelines) -> dict:
    # Where each pipeline reads and writes, as the executor works it out (effective_source and
    # effective_target), and the connector and connection name at each end, so the UI shows them
    # and never re-derives them. One query for all the source connections and one for all the destinations.
    registry = get_registry()

    def rows(model, ids):
        return {r.id: r for r in db.scalars(select(model).where(model.id.in_(ids)))}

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
            getattr(sources.get(p.source_config_id), "name", None),
            getattr(dests.get(p.destination_config_id), "name", None),
        )
    return out


def holding_connections(db: Session, pipeline_ids: Iterable[uuid.UUID]) -> dict:
    # The connection holding each held pipeline, as the answers give it. One query for a list.
    return {
        pipeline_id: {"connection_id": str(c.id), "connection_name": c.name, "state": c.status.value}
        for pipeline_id, c in holders(db, list(pipeline_ids)).items()
    }


def _one(db: Session, p) -> dict:
    last = _latest_runs(db, [p.id]).get(p.id)
    return _serialize(
        p,
        last,
        *_places(db, [p])[p.id],
        held_by=holding_connections(db, [p.id]).get(p.id),
        job=jobs.job_of_pipeline(db, [p.id]).get(p.id),
        job_runs_it=bool(jobs.still_run(db, [p])),
    )


def _serialize(
    p,
    last_run=None,
    reads_from=None,
    writes_to=None,
    source_connector=None,
    destination_connector=None,
    source_connection_name=None,
    destination_connection_name=None,
    *,
    held_by=None,
    job=None,
    job_runs_it=False,
) -> dict:
    return {
        "id": str(p.id),
        "name": p.name,
        "description": p.description,
        # Where its schema history starts.
        "created_at": iso(p.created_at),
        "source_connection_id": str(p.source_config_id),
        "destination_connection_id": str(p.destination_config_id),
        "source_connector": source_connector,
        "destination_connector": destination_connector,
        "source_connection_name": source_connection_name,
        "destination_connection_name": destination_connection_name,
        "stream": p.stream,
        "read_strategy": p.read_strategy.value,
        "write_mode": p.write_mode.value,
        "delete_strategy": p.delete_strategy.value,
        "primary_key_columns": p.primary_key_columns,
        # Only while it covers the key: a record of other columns says nothing of this key.
        "unverified_key": accepted_key(p),
        "read_config": p.read_config,
        "target_config": p.target_config,
        "schedule_type": p.schedule_type.value,
        "schedule_config": p.schedule_config,
        "run_timeout_seconds": p.run_timeout_seconds,
        "max_rows_per_run": p.max_rows_per_run,
        "max_retries": p.max_retries,
        "retry_delay_seconds": p.retry_delay_seconds,
        "backfill": p.backfill,
        "type_change": p.type_change.value,
        "columns_not_in_source": p.columns_not_in_source or [],
        "lineage_columns": p.lineage_columns or [],
        "columns_not_written": p.columns_not_written or [],
        "data_loss_acknowledged": p.data_loss_acknowledged or [],
        "data_loss_unacknowledged": p.data_loss_unacknowledged or [],
        "status": p.status.value,
        "last_run": _run_summary(last_run),
        # Nothing is queued for a pipeline its connection holds, whatever its schedule says, nor
        # for one a job run it was taken out of still runs.
        "next_run": None if held_by or job_runs_it else _next_run(p, last_run),
        "held_by": held_by,
        "reads_from": reads_from,
        "writes_to": writes_to,
        "restart": p.restart_from,
        "job": job,
    }


def require_key_override(actor: Principal, kind: UnverifiedKey | None) -> None:
    # Accepting a key in place of one the source table declares is its own permission (#580): a
    # declared key is the source's word, and this sets it aside. Asked wherever such an
    # acceptance is newly given: create, pre-flight and an edit.
    if kind == UnverifiedKey.REPLACES_SOURCE_KEY and PIPELINES_OVERRIDE_KEY not in actor.permissions:
        raise HTTPException(status_code=403, detail=f"Missing permission: {PIPELINES_OVERRIDE_KEY}")


def require_pre_flight(db: Session, actor: Principal, payload: PipelineValidateRequest) -> None:
    # Pre-flight is a create's check, and an edit's of the pipeline it names: the edit form asks it
    # what a changed key or column list loses (#264). Someone who may edit and not create is
    # answered only for that pipeline's own route, which an edit can't change.
    if PIPELINES_CREATE in actor.permissions:
        return
    if PIPELINES_UPDATE in actor.permissions and payload.pipeline_id is not None:
        row = _pipeline(db, actor.tenant_id, payload.pipeline_id)
        ends = (row.source_config_id, row.destination_config_id)
        same_ends = ends == (payload.source_connection_id, payload.destination_connection_id)
        if same_ends and payload.stream in (None, row.stream):
            return
    raise HTTPException(status_code=403, detail=f"Missing permission: {PIPELINES_CREATE}")


def require_key_override_at_pre_flight(db: Session, actor: Principal, payload: PipelineValidateRequest) -> None:
    # Pre-flight of an existing pipeline's settings sends its stored acceptance back, as the
    # `ferryman` command does for any edit: that gives nothing new, as in an edit (_kept_acceptance).
    asked = payload.accept_unverified_key
    if asked is not None and payload.pipeline_id is not None:
        row = _pipeline(db, actor.tenant_id, payload.pipeline_id)
        kept = accepted_key(
            SimpleNamespace(primary_key_columns=payload.primary_key_columns, unverified_key=row.unverified_key)
        )
        if kept is not None and kept["kind"] == asked.value:
            return
    require_key_override(actor, asked)


def _key_record(kind: UnverifiedKey | None, columns: list[str], by: str) -> dict | None:
    if kind is None:
        return None
    return {"kind": kind.value, "columns": list(columns), "by": by, "at": datetime.now(timezone.utc).isoformat()}


def validate_pipeline(
    db: Session, fernet: Keys, tenant_id: uuid.UUID, payload: PipelineValidateRequest, acknowledged_by: str
) -> dict:
    existing = _pipeline(db, tenant_id, payload.pipeline_id) if payload.pipeline_id is not None else None
    src, dst = _connectors(db, tenant_id, payload.source_connection_id, payload.destination_connection_id)
    read_strategy, write_mode, delete_strategy, *schedule_type = _enums(
        payload.read_strategy, payload.write_mode, payload.delete_strategy, payload.schedule_type
    )
    spec = SimpleNamespace(
        read_strategy=read_strategy,
        write_mode=write_mode,
        delete_strategy=delete_strategy,
        primary_key_columns=payload.primary_key_columns,
        unverified_key=_key_record(payload.accept_unverified_key, payload.primary_key_columns, acknowledged_by),
        max_rows_per_run=payload.max_rows_per_run,
        read_config=payload.read_config,
    )
    try:
        validate_capabilities(spec, src, dst)
        validate_row_cap(spec, src)
        validate_key_acceptance(spec, src)
    except PipelineConfigError as exc:
        return {"valid": False, "errors": [str(exc)]}
    # What the run would write beside the source's columns, for the name checks below (#451).
    writes = SimpleNamespace(delete_strategy=delete_strategy, lineage_columns=payload.lineage_columns)
    src_row = _config_row(db, tenant_id, payload.source_connection_id, "source")
    try:
        # Every check create makes on what was sent, so pre-flight never passes a body create refuses.
        if payload.stream is not None and not payload.stream.strip():
            raise HTTPException(status_code=400, detail="stream is required")
        _type_change(payload.type_change)
        _check_read_config(read_strategy, payload.read_config, payload.primary_key_columns)
        _check_namespace(src, src_row, payload.read_config)
        _check_read_options(src, payload.read_config)
        if schedule_type:
            _check_schedule_config(schedule_type[0], payload.schedule_config, _kept_schedule(existing))
        elif payload.schedule_config:
            raise HTTPException(status_code=400, detail="schedule_config needs its schedule_type")
        _check_retries(payload.max_retries, payload.retry_delay_seconds)
    except HTTPException as exc:
        return {"valid": False, "errors": [exc.detail]}
    dst_row = _config_row(db, tenant_id, payload.destination_connection_id, "destination")
    target_config = payload.target_config or None
    try:
        _refuse_disabled(src_row, dst_row)
        dst = _check_target(dst_row, target_config, writes)
        if payload.stream:
            _check_target_names(dst, dst_row, target_config, payload.stream)
            assert_not_its_source(src, src_row, dst, dst_row, payload.read_config, target_config, payload.stream)
            _assert_target_free(db, dst, dst_row, target_config, payload.stream, payload.pipeline_id)
    except HTTPException as exc:
        return {"valid": False, "errors": [exc.detail]}
    losses: list[dict] = []
    if payload.stream:
        problem, losses = _source_stream_problem(db, fernet, tenant_id, payload, spec, dst)
        if problem:
            return {"valid": False, "errors": [problem], "data_loss": losses}
        problem = _destination_problem(db, fernet, dst, dst_row, target_config, payload.stream)
        if problem:
            return {"valid": False, "errors": [problem], "data_loss": losses}
    return {"valid": True, "errors": [], "data_loss": losses}


def _destination_problem(db: Session, fernet: Keys, dst, dst_row: Connection, target_config, stream: str) -> str | None:
    if dst.namespace_key is None or not dst.namespace_creatable:
        return None
    namespace, _ = effective_target(dst, dst_row.config, target_config, stream)
    conn = None
    try:
        conn = _connected_destination(db, fernet, dst_row, namespace=(target_config or {}).get("namespace"))
        # Exactly, as the run checks it (executor._require_namespace), not folded like the
        # collision checks: folding only ever refuses there, but here it would pass a schema a
        # SQL Server database with a case-sensitive collation doesn't have.
        if namespace not in conn.list_namespaces():
            return (
                f"{dst.namespace_label} '{namespace}' does not exist on the destination (or the "
                "login cannot see it). Create it in the destination step."
            )
    except Exception as exc:
        return f"Could not check the destination: {exc}"
    finally:
        close_quietly(conn)
    return None


def _source_stream_problem(
    db: Session, fernet: Keys, tenant_id: uuid.UUID, payload, spec, dst
) -> tuple[str | None, list[dict]]:
    # A problem with the stream, if any, and what the destination would hold less of (#264).
    row = _config_row(db, tenant_id, payload.source_connection_id, "source")
    pipeline = SimpleNamespace(**{**vars(spec), "stream": payload.stream, "read_config": payload.read_config})
    src = None
    try:
        # The wizard's check, against the same sample its columns came from.
        src = _connected_source(
            db,
            fernet,
            row,
            (payload.read_config or {}).get("namespace"),
            payload.read_config,
            discovery_mode=DiscoveryMode.SAMPLE,
        )
        schema = src.discover(payload.stream)
        src.copied_columns = chosen_columns(payload.read_config)
        validate_source_stream(pipeline, src, schema)
        missing = chosen_columns_problem(pipeline, schema)
        if missing:
            return missing, []
        # The columns the first run would copy, against the destination's limit on names.
        keep = chosen_columns(payload.read_config)
        copied = {c: t for c, t in schema.columns.items() if keep is None or c in keep}
        check_column_names(dst, list(copied))
        losses = data_loss.found(dst, copied, payload.primary_key_columns)
    except PipelineConfigError as exc:
        return str(exc), []
    except Exception as exc:
        return f"Could not check the source: {exc}", []
    finally:
        close_quietly(src)
    return None, losses


def lock_connections(db: Session, actor: Principal, ids: Iterable[uuid.UUID]) -> None:
    # Locked and read afresh, in id order, before the route checks access to them and create
    # reads them: a connection edit locks its row while it works out the pipelines it moves, so
    # a pipeline made meanwhile waits, and is then either among them or made on the new
    # settings, under the access they now have. Access is asked for before the lock too: a request
    # that will be refused never holds up someone else's edit.
    ids = set(ids)
    for connection_id, usable in access.usable_connections(db, actor, ids).items():
        if not usable:
            access.require_use(db, actor, uuid.UUID(connection_id))
    db.scalars(
        select(Connection)
        .where(Connection.tenant_id == actor.tenant_id, Connection.id.in_(ids))
        .order_by(Connection.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()


def create_pipeline(db: Session, tenant_id: uuid.UUID, payload: PipelineCreate, acknowledged_by: str) -> dict:
    src, dst = _connectors(db, tenant_id, payload.source_connection_id, payload.destination_connection_id)
    read_strategy, write_mode, delete_strategy, schedule_type = _enums(
        payload.read_strategy, payload.write_mode, payload.delete_strategy, payload.schedule_type
    )
    spec = SimpleNamespace(
        read_strategy=read_strategy,
        write_mode=write_mode,
        delete_strategy=delete_strategy,
        primary_key_columns=payload.primary_key_columns,
        unverified_key=_key_record(payload.accept_unverified_key, payload.primary_key_columns, acknowledged_by),
        max_rows_per_run=payload.max_rows_per_run,
        read_config=payload.read_config,
    )
    try:
        validate_capabilities(spec, src, dst)
        validate_row_cap(spec, src)
        validate_key_acceptance(spec, src)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not payload.stream.strip():
        raise HTTPException(status_code=400, detail="stream is required")
    _check_read_config(read_strategy, payload.read_config, payload.primary_key_columns)
    src_row = _config_row(db, tenant_id, payload.source_connection_id, "source")
    _check_namespace(src, src_row, payload.read_config)
    _check_read_options(src, payload.read_config)
    _check_schedule_config(schedule_type, payload.schedule_config)
    _check_retries(payload.max_retries, payload.retry_delay_seconds)
    dst_row = _config_row(db, tenant_id, payload.destination_connection_id, "destination")
    # Read under the lock the route took on both rows, so a disable can't commit in between.
    _refuse_disabled(src_row, dst_row)
    target_config = payload.target_config or None
    dst = _check_target(dst_row, target_config)
    _check_target_names(dst, dst_row, target_config, payload.stream)
    assert_not_its_source(src, src_row, dst, dst_row, payload.read_config, target_config, payload.stream)
    lock_database(db, dst, dst_row)
    _assert_target_free(db, dst, dst_row, target_config, payload.stream)
    if dst.target_options:
        # Stored with the defaults the request left out (Snowflake's names): the pipeline keeps
        # the choice it was made with if a default changes, and its page shows it.
        target_config = {**dst.target_options, **(target_config or {})}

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
        unverified_key=spec.unverified_key,
        read_config=payload.read_config,
        target_config=target_config,
        write_mode=write_mode,
        delete_strategy=delete_strategy,
        type_change=_type_change(payload.type_change),
        lineage_columns=_lineage(payload.lineage_columns),
        schedule_type=schedule_type,
        schedule_config=payload.schedule_config,
        run_timeout_seconds=payload.run_timeout_seconds,
        max_rows_per_run=payload.max_rows_per_run,
        max_retries=payload.max_retries,
        retry_delay_seconds=payload.retry_delay_seconds,
        data_loss_acknowledged=data_loss.accepted(
            None,
            [loss.model_dump(by_alias=True, mode="json") for loss in payload.acknowledged_data_loss],
            acknowledged_by,
            datetime.now(timezone.utc),
        )
        or None,
        status=PipelineStatus.ACTIVE,
    )
    db.add(row)
    db.add(PipelineSlot(pipeline_id=row.id))
    with conflict(db, "A pipeline with this name already exists"):
        db.commit()
    db.refresh(row)
    return _one(db, row)


def list_pipelines(db: Session, tenant_id: uuid.UUID, status=None, name: str | None = None) -> list[dict]:
    query = select(Pipeline).where(Pipeline.tenant_id == tenant_id)
    if status is not None:
        query = query.where(Pipeline.status == status)
    if name:
        query = query.where(Pipeline.name.icontains(name, autoescape=True))
    rows = db.scalars(query).all()
    latest = _latest_runs(db, [p.id for p in rows])
    places = _places(db, rows)
    held = holding_connections(db, [p.id for p in rows])
    in_job = jobs.job_of_pipeline(db, [p.id for p in rows])
    run_by_jobs = jobs.still_run(db, rows)
    return [
        _serialize(
            p,
            latest.get(p.id),
            *places[p.id],
            held_by=held.get(p.id),
            job=in_job.get(p.id),
            job_runs_it=p.id in run_by_jobs,
        )
        for p in rows
    ]


def _pipeline(db: Session, tenant_id: uuid.UUID, pipeline_id: uuid.UUID, lock=False) -> Pipeline:
    return get_in_tenant(db, Pipeline, pipeline_id, tenant_id, "Pipeline", lock=lock, afresh=False)


def get_pipeline(db: Session, tenant_id: uuid.UUID, pipeline_id: uuid.UUID) -> dict:
    row = _pipeline(db, tenant_id, pipeline_id)
    return _one(db, row)


_BEHAVIOR_FIELDS = (
    "read_strategy",
    "write_mode",
    "delete_strategy",
    "primary_key_columns",
    "read_config",
    "type_change",
    "lineage_columns",
)


def _refuse_a_job_step(db: Session, row: Pipeline) -> None:
    # A job's step runs when its job reaches it, and only then (#213): a schedule of its own would
    # start it between the job's steps, and a job can't lose a step from under it.
    job = jobs.job_of_pipeline(db, [row.id]).get(row.id)
    if job is not None:
        raise HTTPException(
            status_code=409,
            detail=f"This pipeline is a step of the job '{job['name']}'. Take it out of the job first.",
        )


def _kept_acceptance(actor: Principal, row: Pipeline, patch: dict, key: list[str]) -> dict | None:
    # The record of an accepted key after an edit. A stored one stays, with who gave it, while the
    # key's columns do, and goes with them: it covered those columns alone. One the edit asks for
    # is recorded anew, under its own permission, unless it is the stored one sent back.
    kept = accepted_key(SimpleNamespace(primary_key_columns=key, unverified_key=row.unverified_key))
    if "accept_unverified_key" not in patch:
        return kept
    asked = patch["accept_unverified_key"]
    if asked is None:
        return None
    if kept is not None and kept["kind"] == asked.value:
        return kept
    require_key_override(actor, asked)
    return _key_record(asked, key, actor.name)


def update_pipeline(
    db: Session, actor: Principal, pipeline_id: uuid.UUID, payload: PipelineUpdate
) -> tuple[dict, bool, list[dict]]:
    # The pipeline as saved, whether this edit gave it an accepted key and the data loss it
    # newly accepted (for the audit entry): told here, under the row's lock, so an acceptance
    # another request gave meanwhile is not taken for this one's.
    tenant_id = actor.tenant_id
    # Locked, like a restart request: a connection edit moving this pipeline locks it to decide
    # whether it restarts, so a strategy edit can't change that between its read and its commit.
    row = _pipeline(db, tenant_id, pipeline_id, lock=True)

    patch = payload.model_dump(exclude_unset=True)
    accepting = [loss.model_dump(by_alias=True, mode="json") for loss in payload.acknowledged_data_loss or []]
    src, dst = _connectors(db, tenant_id, row.source_config_id, row.destination_config_id)
    _refuse_a_moved_route(row, patch, _editable_target(dst.target_schema))
    target_config = _kept_target(dst, row.target_config, patch)
    merged = {f: patch.get(f, getattr(row, f)) for f in _BEHAVIOR_FIELDS}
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
    lineage = _lineage(merged["lineage_columns"])
    unverified_key = _kept_acceptance(actor, row, patch, merged["primary_key_columns"])
    key_given = unverified_key is not None and unverified_key != row.unverified_key
    if schedule_type != ScheduleType.MANUAL:
        _refuse_a_job_step(db, row)

    # The executor has already read config for an in-flight run, so a behavior change
    # would only surface on the next one. Compare merged-vs-current so a no-op patch
    # (or a name/schedule edit) is never blocked.
    changed_behavior = (
        read_strategy != row.read_strategy
        or write_mode != row.write_mode
        or delete_strategy != row.delete_strategy
        or merged["primary_key_columns"] != row.primary_key_columns
        or unverified_key != row.unverified_key
        or merged["read_config"] != row.read_config
        or type_change != row.type_change
        or lineage != row.lineage_columns
    )
    if changed_behavior:
        # A retry waiting out its backoff would run under the old behavior: the edit replaces it.
        cancel_queued(
            db,
            [pipeline_id],
            "Canceled: the pipeline's behavior was changed",
            cause=CancelCause.EDIT,
            waiting_only=True,
        )
        active = db.scalar(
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
    if (
        restart is not None
        and restart.get("from") == "run"
        and (
            read_strategy != ReadStrategy.INCREMENTAL
            or (merged["read_config"] or {}).get("cursor_column") != restart.get("cursor_column")
        )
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
        unverified_key=unverified_key,
        # A strategy edit away from INCREMENTAL with a cap still set is refused, as a cap set
        # on another strategy is.
        max_rows_per_run=patch.get("max_rows_per_run", row.max_rows_per_run),
        read_config=merged["read_config"],
    )
    try:
        validate_capabilities(spec, src, dst)
        validate_row_cap(spec, src)
        validate_key_acceptance(spec, src)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    _check_schedule_config(schedule_type, patch.get("schedule_config", row.schedule_config), row.schedule_config)
    _check_retries(patch.get("max_retries", row.max_retries), patch.get("retry_delay_seconds", row.retry_delay_seconds))

    _check_read_config(read_strategy, merged["read_config"], merged["primary_key_columns"])

    row.read_strategy = read_strategy
    row.write_mode = write_mode
    row.delete_strategy = delete_strategy
    if schedule_type == ScheduleType.SLA_DRIVEN and row.schedule_type != ScheduleType.SLA_DRIVEN:
        # Its SLA counts from here, not from its last run under another schedule (#252).
        row.sla_since = datetime.now(timezone.utc)
    if schedule_type == ScheduleType.TIME_OF_DAY and (
        row.schedule_type != schedule_type
        or not same_schedule(patch.get("schedule_config", row.schedule_config), row.schedule_config)
    ):
        # Only set times from here on are run: one added for earlier today is tomorrow's (#430).
        # The same times sent back in another order, or with every day listed, are no change: the
        # edit form sends them sorted, and moving the line would drop a run that is overdue.
        row.schedule_since = database_now(db)
    row.schedule_type = schedule_type
    row.primary_key_columns = merged["primary_key_columns"]
    row.unverified_key = unverified_key
    row.read_config = merged["read_config"]
    row.type_change = type_change
    row.lineage_columns = lineage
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
    # Not a behavior change either: the scheduler reads them when a run fails, and a retry
    # already queued keeps the wait it was given.
    if "max_retries" in patch:
        row.max_retries = patch["max_retries"]
    if "retry_delay_seconds" in patch:
        row.retry_delay_seconds = patch["retry_delay_seconds"]
    # Not a behavior change either: a target setting an edit may change moves no row and no
    # name, and a run under way keeps the one its destination was made with.
    row.target_config = target_config
    # The losses this edit accepts (#264): one already accepted keeps its first record, and one a
    # run found meanwhile and this names is no longer waiting.
    losses_given = data_loss.unacknowledged(accepting, row.data_loss_acknowledged)
    if losses_given:
        row.data_loss_acknowledged = data_loss.accepted(
            row.data_loss_acknowledged, losses_given, actor.name, datetime.now(timezone.utc)
        )
        row.data_loss_unacknowledged = (
            data_loss.unacknowledged(row.data_loss_unacknowledged or [], row.data_loss_acknowledged) or None
        )

    with conflict(db, "A pipeline with this name already exists"):
        db.commit()
    db.refresh(row)
    return _one(db, row), key_given, losses_given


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


def set_status(db: Session, tenant_id: uuid.UUID, pipeline_id: uuid.UUID, action: str) -> dict:
    # Locked like trigger_run: a delete holds the row from its last check to its commit, so
    # a status change made in that window waits and then finds the pipeline gone.
    row = _pipeline(db, tenant_id, pipeline_id, lock=True)
    allowed_from, status = _TRANSITIONS[action]
    if row.status not in allowed_from:
        raise HTTPException(status_code=409, detail=f"Cannot {action} a {row.status.value.lower()} pipeline")
    if status == PipelineStatus.ACTIVE and row.status != PipelineStatus.ACTIVE:
        # Its SLA counts from here: time paused or disabled isn't lateness (#252).
        row.sla_since = datetime.now(timezone.utc)
    row.status = status
    if action == "pause":
        # Pausing stops what the scheduler queued too (a retry, the next part of a capped read);
        # a manual run still runs while paused (#127).
        cancel_queued(db, [row.id], "Canceled: the pipeline was paused", cause=CancelCause.PAUSE, waiting_only=False)
    db.commit()
    db.refresh(row)
    return _one(db, row)


def acknowledge_data_loss(db: Session, actor: Principal, pipeline_id: uuid.UUID, losses: list[dict]) -> dict:
    # Accepts what the latest run found that nobody had (#264), exactly as the caller saw it: a run
    # that found something else meanwhile is refused, so nothing is accepted unseen. Saved on the
    # pipeline in this transaction; the route records the audit event after.
    row = _pipeline(db, actor.tenant_id, pipeline_id, lock=True)
    if not row.data_loss_unacknowledged:
        raise HTTPException(status_code=409, detail="This pipeline has no data loss waiting to be acknowledged.")
    if not data_loss.same(losses, row.data_loss_unacknowledged):
        raise HTTPException(
            status_code=409,
            detail="The data loss to acknowledge is not what the latest run found: look at the pipeline again.",
        )
    row.data_loss_acknowledged = data_loss.accepted(
        row.data_loss_acknowledged, row.data_loss_unacknowledged, actor.name, datetime.now(timezone.utc)
    )
    row.data_loss_unacknowledged = None
    db.commit()
    db.refresh(row)
    return _one(db, row)


def _connected_destination(db: Session, fernet: Keys, dest_row, namespace: str | None = None):
    dest = get_registry().get_destination(dest_row.connector)
    resolved = resolve_stored(
        db, fernet, dest_row.config, dest_row.cloud_credential_id, connector=dest, tenant_id=dest_row.tenant_id
    )
    dest.connect(apply_namespace(dest, resolved, namespace))
    return dest


def _connected_source(
    db: Session, fernet: Keys, src_row: Connection, namespace: str | None = None, read_config=None, **settings
):
    src = make_source(get_registry(), src_row.connector, read_config, **settings)
    resolved = resolve_stored(
        db, fernet, src_row.config, src_row.cloud_credential_id, connector=src, tenant_id=src_row.tenant_id
    )
    src.connect(apply_namespace(src, resolved, namespace))
    return src


def _assert_no_active_run(db: Session, pipeline_id: uuid.UUID, *, waiting_allowed: bool = False) -> None:
    # waiting_allowed: a retry waiting out its backoff doesn't count, for a caller that cancels it
    # later, under the pipeline's lock (delete).
    query = (
        select(PipelineRun.id)
        .where(PipelineRun.pipeline_id == pipeline_id)
        .where(PipelineRun.status.in_(ACTIVE_RUN_STATUSES))
    )
    if waiting_allowed:
        query = query.where(
            ~(
                (PipelineRun.status == RunStatus.QUEUED)
                & PipelineRun.scheduled_for.is_not(None)
                & (PipelineRun.scheduled_for > datetime.now(timezone.utc))
            ),
        )
    active = db.scalars(query.limit(1)).first()
    if active is not None:
        raise HTTPException(status_code=409, detail="Pipeline has a run in progress")


def _assert_no_run_stopping(db: Session, pipeline_id: uuid.UUID) -> None:
    # For a delete only: a run canceled or timed out whose worker has not yet let go. Deleting its
    # row would drop its hold on its connections' limits, and that worker may still be writing the
    # table a delete drops. Anything that leaves the run's row alone (a restart) doesn't wait.
    stopping = db.scalars(
        select(PipelineRun.id).where(PipelineRun.pipeline_id == pipeline_id, holding()).limit(1)
    ).first()
    if stopping is not None:
        raise HTTPException(
            status_code=409,
            detail="The pipeline's last run is still stopping: its worker has not let go of the connections "
            "yet. Try again in a moment.",
        )


def _assert_table_not_shared(
    db: Session, row: Pipeline, dst, dst_row: Connection, namespace: str | None, table: str
) -> None:
    # Tenant-scoped by necessity: another tenant's connection could point at the same
    # physical table and would be invisible here. The typed confirmation guards that.
    others = others_writing(db, dst, dst_row, namespace, table, exclude_id=row.id)
    if others:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Destination table {target_label(namespace, table)} is also used by: "
                f"{', '.join(others)}. Delete them before dropping the table."
            ),
        )


def _slot_left(name: str, reason) -> str:
    return f"Replication slot for {name} could not be dropped: {reason}"


def _source_keeps_slots(db: Session, row: Pipeline) -> bool:
    src_row = cast(Connection, db.get(Connection, row.source_config_id))
    try:
        return get_registry().source_type(src_row.connector).drop_slots is not BaseSource.drop_slots
    except KeyError:
        return row.read_strategy == ReadStrategy.CDC


def _read_by_cdc(db: Session, row: Pipeline) -> bool:
    # Now, or in a run still kept: one switched off CDC keeps its slot until a run after the edit
    # drops it, and a slot nothing reads holds its source's WAL until the disk is full.
    if row.read_strategy == ReadStrategy.CDC:
        return True
    read_from = PipelineRun.checkpoint_data["lsn"].as_string()
    return db.scalar(select(exists().where(PipelineRun.pipeline_id == row.id, read_from.is_not(None)))) or False


def _cleanup_slots(db: Session, fernet: Keys, row: Pipeline) -> list[str]:
    # Runs after the row is deleted, so this pipeline's own slot is reclaimed, with any other this
    # deployment no longer reads.
    src = None
    try:
        src_row = cast(Connection, db.get(Connection, row.source_config_id))
        src = _connected_source(db, fernet, src_row)
        left = src.drop_slots(unused_slots(db, also=[row.id.hex]))
        if row.id.hex in left:
            return [_slot_left(row.name, left[row.id.hex])]
        return []
    except Exception as exc:
        return [_slot_left(row.name, exc)]
    finally:
        close_quietly(src)


def _restore_status(db: Session, pipeline_id: uuid.UUID, original_status) -> None:
    # Conditional, so a status another request set meanwhile is not overwritten.
    db.rollback()
    db.execute(
        sa_update(Pipeline)
        .where(Pipeline.id == pipeline_id, Pipeline.status == PipelineStatus.DISABLED)
        .values(status=original_status)
        .execution_options(synchronize_session=False)
    )
    db.commit()


def _lock_and_recheck(db: Session, pipeline_id: uuid.UUID) -> None:
    # The last checks run under a row lock that _delete_rows' commit releases, and set_status
    # and trigger_run take the same lock: an `enable` or a Run now arriving after this point
    # waits, then finds the pipeline gone. Checked earlier, in a transaction of their own,
    # they left a window in which a request could reopen a pipeline about to be deleted.
    db.expire_all()
    locked = db.get(Pipeline, pipeline_id, with_for_update=True, populate_existing=True)
    if locked is None:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    if locked.status != PipelineStatus.DISABLED:
        raise HTTPException(status_code=409, detail="The pipeline was changed while it was being deleted.")
    # A job that took it as a step since the first check did so under this lock.
    _refuse_a_job_step(db, locked)
    # A run claimed just before the disable can still be starting; deleting its rows under a
    # live worker would let it recreate what was just dropped. Every run the scheduler queued and
    # no worker took goes with it, not only one still waiting: a retry the early check passed can
    # have fallen due during the destination work, and refusing now would restore a pipeline
    # whose table may be dropped. The pipeline is DISABLED, so a worker would cancel it anyway.
    cancel_queued(db, [pipeline_id], "Canceled: the pipeline was deleted", cause=CancelCause.DELETE, waiting_only=False)
    _assert_no_active_run(db, pipeline_id)
    _assert_no_run_stopping(db, pipeline_id)


def _restart_for_a_dropped_table(db: Session, pipeline_id: uuid.UUID) -> None:
    # Committed before the drop: a delete refused after it, or cut off, leaves the pipeline, whose
    # stored watermark is past every row the dropped table held. Marked, so the restart API won't
    # cancel it. A moved connection's restart already reads from the beginning.
    row = db.get(Pipeline, pipeline_id, with_for_update=True, populate_existing=True)
    if row is not None:
        if (row.restart_from or {}).get("because") is None:
            row.restart_from = {"from": "start", "set_at": database_now(db).isoformat(), "because": "table"}
        row.restart_id = uuid.uuid4()
    db.commit()


def delete_pipeline(
    db: Session, fernet: Keys, tenant_id: uuid.UUID, pipeline_id: uuid.UUID, drop_destination_table=False
):
    row = _pipeline(db, tenant_id, pipeline_id)
    _refuse_a_job_step(db, row)

    # Disable first, committed: the scheduler, retries and Run now all refuse a non-ACTIVE
    # pipeline, so no run can be queued while the destination is cleaned up. A run that
    # started in that window used to recreate the table this delete had just dropped.
    original_status = row.status
    # Read now: after the commits below the instance is expired, and if another request has
    # deleted the row meanwhile, touching it in an error handler raises over the real error.
    pid = row.id
    row.status = PipelineStatus.DISABLED
    # A run its connection holds goes now, in the transaction that disables the pipeline (pipeline,
    # then runs): no worker can take it while it is held, and left for the last step it was no
    # longer held if the connection came back during the destination work, counted there as a run
    # in progress, and the pipeline was restored with its table already dropped. A manual run
    # among them: the delete was asked for after it.
    db.flush()
    cancel_queued(
        db,
        [pid],
        "Canceled: the pipeline was deleted",
        cause=CancelCause.DELETE,
        waiting_only=False,
        held_only=True,
    )
    db.commit()

    staging = staging_table_name(row.id)
    dest = None
    warnings: list[str] = []
    try:
        # A retry waiting out its backoff goes with the pipeline, canceled in the last step under
        # the pipeline's lock: locking its run row here, across the destination work, took the
        # locks in the reverse of the pipeline-then-run order everything else uses.
        _assert_no_active_run(db, row.id, waiting_allowed=True)
        _assert_no_run_stopping(db, row.id)
        dest_row = cast(Connection, db.get(Connection, row.destination_config_id))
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
            _assert_table_not_shared(db, row, dst_cls, dest_row, namespace, table)
        try:
            dest = _connected_destination(db, fernet, dest_row, namespace=(row.target_config or {}).get("namespace"))
            if drop_destination_table:
                # Fatal: the pipeline is the only record of which table needed cleanup, so
                # it must survive a failed drop.
                _restart_for_a_dropped_table(db, pid)
                try:
                    dest.drop_final_table(table)
                finally:
                    # Again: enabled meanwhile, the pipeline may have run and cleared the first, and
                    # a run still going clears only the one it read.
                    _restart_for_a_dropped_table(db, pid)
        except Exception as exc:
            if drop_destination_table:
                raise HTTPException(status_code=502, detail=f"Could not drop destination table {table}: {exc}")
            warnings.append(f"Could not reach the destination to clean up {staging}: {exc}")
        if dest is not None:
            try:
                dest.drop_staging_table(staging)
            except Exception as exc:
                warnings.append(f"Staging table {staging} could not be dropped: {exc}")
    except Exception:
        # Any failure, not only an HTTPException: the pipeline was already committed as
        # DISABLED and nothing was deleted.
        _restore_status(db, pid, original_status)
        raise
    finally:
        close_quietly(dest)

    try:
        _lock_and_recheck(db, pid)
        keeps_slots = _source_keeps_slots(db, row)
        had_slot = keeps_slots and _read_by_cdc(db, row)
        _delete_rows(db, row)
    except Exception:
        _restore_status(db, pid, original_status)
        raise

    if keeps_slots:
        left = _cleanup_slots(db, fernet, row)
        if had_slot:
            warnings.extend(left)
        elif left:
            # Most likely one that never was: said to the operator, not to whoever deleted it.
            log.warning("%s; it has never read by change capture, so it may have none", left[0])
    return warnings


# Children are removed explicitly: no foreign key here has an ON DELETE CASCADE.
def _delete_rows(db: Session, row: Pipeline) -> None:
    # A subquery, not a list of ids: one bound parameter per run is slow for a long history
    # and fails past the driver's parameter limit.
    # Runs before their claims, in id order, as everything that takes both does: a claim left by a
    # worker that went silent after its run ended is one a sweep may be taking.
    claimed = exists().where(RunClaim.run_id == PipelineRun.id)
    db.scalars(
        select(PipelineRun.id)
        .where(PipelineRun.pipeline_id == row.id, claimed)
        .order_by(PipelineRun.id)
        .with_for_update()
    ).all()
    db.execute(
        sa_delete(RunClaim).where(RunClaim.run_id.in_(select(PipelineRun.id).where(PipelineRun.pipeline_id == row.id)))
    )
    db.execute(sa_delete(SchemaChangeEvent).where(SchemaChangeEvent.pipeline_id == row.id))
    db.execute(sa_delete(PipelineRun).where(PipelineRun.pipeline_id == row.id))
    db.delete(row)
    db.commit()
