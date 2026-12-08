from ferryman import cloud
from ferryman.config import Settings
from ferryman.connectors.validation import connection_cloud_needs, connection_schema, role_connectors
from ferryman.enums import (
    CHANGE_READS,
    DeleteStrategy,
    ReadStrategy,
    RunStatus,
    ScheduleType,
    TypeChangePolicy,
    WriteMode,
)

# Human descriptions (tooltip copy) live in the API layer, not the engine core.
_DESCRIPTIONS = {
    "read_strategy": {
        "FULL_LOAD": "Reads the entire table every run. Simplest; required for Replace and snapshot deletes.",
        "INCREMENTAL": "Reads only rows newer than the last run, by a cursor column. Efficient for append/update-heavy tables.",
        "CDC": "Streams inserts, updates and deletes from the database log. Auto-snapshots existing rows on the first run.",
        "CHANGE_TRACKING": "Reads inserts, updates and deletes from SQL Server change tracking. Auto-snapshots "
        "existing rows on the first run.",
    },
    "write_mode": {
        "APPEND": "Insert new rows; rows whose primary key already exists are skipped (no updates).",
        "MERGE": "Upsert on the primary key — insert new rows, update existing ones.",
        "REPLACE": "Replace the whole destination table with the latest full snapshot.",
    },
    "delete_strategy": {
        "IGNORE": "Deletes at the source are not propagated to the destination.",
        "HARD_DELETE": "Rows deleted (or absent) at the source are deleted from the destination.",
        "SOFT_DELETE": "Rows deleted (or absent) at the source are marked with a _deleted_at timestamp "
        "instead of being removed.",
    },
    "type_change": {
        "STOP": "Stop the pipeline with a configuration error until someone changes the destination column.",
        "REBUILD": "Change the destination column: convert its values, or keep them in a renamed "
        "column and refill it from the source.",
    },
    "schedule_type": {
        "FIXED_INTERVAL": "Run on a fixed cadence (every N minutes/hours).",
        "SLA_DRIVEN": "Run as needed to meet a freshness SLA.",
        "TIME_OF_DAY": "Run at set times of day, in a time zone, on every day or chosen days of the week.",
        "MANUAL": "Run only when triggered manually.",
    },
    "run_status": {
        "QUEUED": "Waiting for a worker, or for room under its connection's limit.",
        "CLAIMED": "A worker has claimed it, not started yet.",
        "RUNNING": "Extracting from the source.",
        "STAGED": "Extracted; writing to the destination.",
        "MERGING": "Applying staged rows to the final table.",
        "SUCCEEDED": "Completed successfully.",
        "FAILED": "Failed; retried while the pipeline has retries left.",
        "CANCELED": "Stopped before completing.",
        "CONFIG_ERROR": "Misconfigured — terminal, never retried.",
    },
}

# Structured form of the strategy/mode matrix (mirrors connectors/validation.py) so the
# wizard can hide invalid options client-side; the server re-validates authoritatively.
_CONSTRAINTS = {
    "read_strategy_forces_write_mode": {"CDC": "MERGE", "CHANGE_TRACKING": "MERGE"},
    "write_mode_requires_read_strategy": {"REPLACE": ["FULL_LOAD"]},
    "delete_strategy_requires_read_strategy": {
        "HARD_DELETE": ["FULL_LOAD", "CDC", "CHANGE_TRACKING"],
        "SOFT_DELETE": ["FULL_LOAD", "CDC", "CHANGE_TRACKING"],
    },
    "delete_strategy_requires_write_mode": {"SOFT_DELETE": ["MERGE"]},
    "primary_key_required": True,
}


def _options(enum_cls, key):
    return [{"value": m.value, "description": _DESCRIPTIONS[key].get(m.value, "")} for m in enum_cls]


def build_options() -> dict:
    return {
        "read_strategies": _options(ReadStrategy, "read_strategy"),
        "write_modes": _options(WriteMode, "write_mode"),
        "delete_strategies": _options(DeleteStrategy, "delete_strategy"),
        "type_change_policies": _options(TypeChangePolicy, "type_change"),
        "schedule_types": _options(ScheduleType, "schedule_type"),
        "run_statuses": _options(RunStatus, "run_status"),
        "constraints": _CONSTRAINTS,
        "run_timeout_default_seconds": Settings().run_timeout_seconds,
    }


def _cloud_sign_in(connector) -> list[str] | None:
    return list(cloud.DATABASES[connector.cloud_database]) if connector.cloud_database else None


def build_connectors(registry) -> list[dict]:
    out = []
    for name in registry.list_sources():
        src = registry.get_source(name)
        offers_cdc = bool(CHANGE_READS & set(src.supported_strategies))
        out.append(
            {
                "name": name,
                "display_name": src.display_name or name,
                "role": "source",
                "config_schema": src.config_schema,
                "supported_strategies": [s.value for s in src.supported_strategies],
                "namespace": (
                    {
                        "key": src.namespace_key,
                        "label": src.namespace_label,
                        "default": src.default_namespace,
                        "separator": src.namespace_separator,
                    }
                    if src.namespace_key
                    else None
                ),
                "names_ignore_case": src.names_ignore_case,
                "browsable_streams": src.browsable_streams,
                "cdc_prerequisites": list(src.cdc_prerequisites) if offers_cdc and src.cdc_prerequisites else None,
                "change_read_deletes": src.change_read_deletes,
                "row_cap": src.row_cap_problem({}) is None,
                "read_schema": src.read_schema or None,
                "cloud_sign_in": _cloud_sign_in(src),
                "cloud_replaces": list(src.cloud_replaces) if src.cloud_database else None,
                "cloud_needs": dict(src.cloud_needs) if src.cloud_database else None,
            }
        )
    for name in registry.list_destinations():
        dst = registry.get_destination(name)
        out.append(
            {
                "name": name,
                "display_name": dst.display_name or name,
                "role": "destination",
                "config_schema": dst.config_schema,
                "supported_write_modes": [w.value for w in dst.supported_write_modes],
                "supported_delete_strategies": [d.value for d in dst.supported_delete_strategies],
                "namespace": (
                    {
                        "key": dst.namespace_key,
                        "label": dst.namespace_label,
                        "default": dst.default_namespace,
                        "creatable": dst.namespace_creatable,
                        "separator": dst.namespace_separator,
                    }
                    if dst.namespace_key
                    else None
                ),
                "names_ignore_case": dst.names_ignore_case,
                "runs_sql": dst.runs_sql,
                "target_schema": dst.target_schema or None,
                "max_name_bytes": dst.max_name_bytes,
                "max_name_chars": dst.max_name_chars,
                "cloud_sign_in": _cloud_sign_in(dst),
                "cloud_replaces": list(dst.cloud_replaces) if dst.cloud_database else None,
                "cloud_needs": dict(dst.cloud_needs) if dst.cloud_database else None,
            }
        )
    # A connector that is both may make a connection that is both: one set of settings for
    # both roles (connection_schema), which is what the connection form shows for it.
    for name in registry.list_sources():
        if name not in registry.list_destinations():
            continue
        both = role_connectors(registry, name, ("source", "destination"))
        src = both["source"]
        out.append(
            {
                "name": name,
                "display_name": src.display_name or name,
                "role": "both",
                "config_schema": connection_schema(both),
                "cloud_sign_in": _cloud_sign_in(src),
                "cloud_replaces": list(src.cloud_replaces) if src.cloud_database else None,
                "cloud_needs": connection_cloud_needs(both) if src.cloud_database else None,
            }
        )
    return out
