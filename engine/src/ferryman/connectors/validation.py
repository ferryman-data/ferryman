from typing import Any, cast

import jsonschema

from ferryman.connectors.base import DELETED_AT, LINEAGE_COLUMNS, BaseDestination, BaseSource, SourceSchema
from ferryman.enums import CHANGE_READS, DeleteStrategy, ReadStrategy, UnverifiedKey, WriteMode
from ferryman.errors import PipelineConfigError

CONNECTION_ROLES = ("source", "destination")
# What a property may say differently as a source and as a destination; anything else must
# agree, or one connection's settings could not satisfy both.
_ROLE_WORDING = {"description", "examples"}


def role_connectors(registry, connector: str, roles) -> dict:
    # The connector class instance for each role a connection has. KeyError when the connector
    # has no implementation for one of them.
    get = {"source": registry.get_source, "destination": registry.get_destination}
    return {role: get[role](connector) for role in CONNECTION_ROLES if role in roles}


def connection_schema(connectors: dict) -> dict:
    # The settings of a connection with these roles (role_connectors): one role's config_schema,
    # or, for both, one schema that takes each role's settings. A property both declare keeps
    # the source's wording, and its description says both.
    if len(connectors) == 1:
        return next(iter(connectors.values())).config_schema
    src = connectors["source"].config_schema
    dst = connectors["destination"].config_schema
    properties = dict(src.get("properties", {}))
    for key, prop in dst.get("properties", {}).items():
        mine = properties.get(key)
        if mine is None:
            properties[key] = prop
            continue
        differs = {k for k in set(mine) | set(prop) if mine.get(k) != prop.get(k)}
        if differs - _ROLE_WORDING:
            raise ValueError(
                f"{connectors['source'].name}: '{key}' differs as a source and as a destination "
                f"({', '.join(sorted(differs - _ROLE_WORDING))})"
            )
        if "description" in differs and mine.get("description") and prop.get("description"):
            properties[key] = {
                **mine,
                "description": _both_wordings(mine["description"], prop["description"]),
            }
        elif "description" in differs:
            properties[key] = {**mine, "description": mine.get("description") or prop["description"]}
    required = list(src.get("required", []))
    required += [k for k in dst.get("required", []) if k not in required]
    return {**src, "properties": properties, "required": required}


def _both_wordings(source: str, destination: str) -> str:
    return f"As a source: {source} As a destination: {destination}"


def connection_cloud_needs(connectors: dict) -> dict:
    # Per cloud, what its sign-in needs for a connection with these roles: a connection that is
    # both needs what each role does (Blob Storage: Reader to read, Contributor to write).
    if len(connectors) == 1:
        return dict(next(iter(connectors.values())).cloud_needs)
    src = connectors["source"].cloud_needs
    dst = connectors["destination"].cloud_needs
    out = {}
    for cloud in {**src, **dst}:
        if cloud not in dst or src.get(cloud) == dst[cloud]:
            out[cloud] = src[cloud]
        elif cloud not in src:
            out[cloud] = dst[cloud]
        else:
            out[cloud] = _both_wordings(src[cloud], dst[cloud])
    return out


def settings_for(connector, config: dict, registry) -> dict:
    # A connection that is both a source and a destination stores both roles' settings; each
    # connector gets only its own (Azure SQL's page_size is the source's). Only the settings
    # the other role alone declares are left out, so anything else still meets the schema.
    own_role, other_role = (
        ("destination", "source") if isinstance(connector, BaseDestination) else ("source", "destination")
    )
    try:
        registered = role_connectors(registry, cast(str, getattr(connector, "name", None)), CONNECTION_ROLES)
    except KeyError:
        return config
    if type(registered[own_role]) is not type(connector):
        return config  # not the registered connector of that name (a test double)
    own = set(connector.config_schema.get("properties", {}))
    only_other = set(registered[other_role].config_schema.get("properties", {})) - own
    return {k: v for k, v in config.items() if k not in only_other}


def validate_connector_config(connector, config: dict, schema: dict | None = None) -> None:
    # Validate the resolved config against the connector's declared JSON Schema (or a
    # connection's, connection_schema) so a misconfiguration is terminal (CONFIG_ERROR) instead
    # of a retryable connect failure.
    if schema is None:
        schema = getattr(connector, "config_schema", None)
    if not isinstance(schema, dict) or not schema:
        return
    problem = connector_config_problem(config, schema)
    if problem is not None:
        path, words = problem
        raise PipelineConfigError(f"{connector.name} config invalid: {words} (at {'.'.join(path) or '<root>'})")


def connector_config_problem(config: dict, schema: dict) -> tuple[list[str], str] | None:
    # Where a config breaks its schema, and how. Never jsonschema's own words for a value, nor its
    # exception, which a run's stored traceback would print: both quote the value, and it may be a
    # secret. Its words for a key (missing, unknown) quote only the key.
    try:
        jsonschema.validate(instance=config, schema=schema)
    except jsonschema.ValidationError as exc:
        return [str(part) for part in exc.absolute_path], _broken_rule(exc)
    return None


def _broken_rule(exc: jsonschema.ValidationError) -> str:
    rule, wanted = str(exc.validator), cast(Any, exc.validator_value)
    if rule in ("required", "additionalProperties"):
        return exc.message
    if rule == "type":
        return f"must be of type {' or '.join(wanted) if isinstance(wanted, list) else wanted}"
    if rule == "enum":
        return f"must be one of {', '.join(str(choice) for choice in wanted)}"
    if rule in ("minimum", "maximum"):
        return f"must be at {'least' if rule == 'minimum' else 'most'} {wanted}"
    return f"does not meet the connector's rule for it ({rule})"


def apply_namespace(source, config: dict, namespace: str | None) -> dict:
    # A pipeline may name the namespace (schema, database) only when its connection leaves it
    # unset. If both are set and differ the run fails here, before connecting: reading a
    # same-named table from another namespace would be silent and wrong.
    if not namespace:
        return config
    key = getattr(source, "namespace_key", None)
    if key is None:
        raise PipelineConfigError(f"{source.name} has no namespace, so the pipeline cannot set one")
    configured = config.get(key)
    if not configured:
        return {**config, key: namespace}
    if configured != namespace:
        raise PipelineConfigError(
            f"The connection is set to {key} '{configured}' but the pipeline asks for '{namespace}'"
        )
    return config


def checked_read_options(source, read_config: dict | None) -> dict:
    # The pipeline's settings on how to read its stream (read_config.options), checked against
    # what the source declares it takes: what a source is made with (make_source). `source` is
    # the connector's class, or an instance of it.
    options = (read_config or {}).get("options")
    if options is None:
        return {}
    schema = getattr(source, "read_schema", None)
    if not isinstance(schema, dict) or not schema:
        raise PipelineConfigError(f"{source.name} takes no read options")
    try:
        jsonschema.validate(instance=options, schema=schema)
    except jsonschema.ValidationError as exc:
        where = ".".join(str(p) for p in exc.absolute_path) or "<root>"
        raise PipelineConfigError(f"{source.name} read options invalid: {exc.message} (at {where})") from exc
    return dict(options)


def make_source(registry, connector: str, read_config: dict | None = None, **settings):
    # The source a pipeline reads with: made with its read settings, checked first, and whatever
    # else its caller knows (BaseSource.__init__).
    options = checked_read_options(registry.source_type(connector), read_config)
    return registry.get_source(connector, read_options=options, **settings)


def validate_target_config(destination, target_config: dict | None) -> None:
    # Where a pipeline writes, checked against what the destination declares it takes.
    if not target_config:
        return
    schema = getattr(destination, "target_schema", None)
    if not isinstance(schema, dict) or not schema:
        raise PipelineConfigError(f"{destination.name} takes no target settings")
    try:
        jsonschema.validate(instance=target_config, schema=schema)
    except jsonschema.ValidationError as exc:
        where = ".".join(str(p) for p in exc.absolute_path) or "<root>"
        raise PipelineConfigError(f"{destination.name} target invalid: {exc.message} (at {where})") from exc


def target_options(destination, target_config: dict | None) -> dict:
    # Those of the pipeline's target settings that aren't where it writes (namespace, table), with
    # the defaults the destination's target_schema declares: Snowflake's `names`.
    properties = ((getattr(destination, "target_schema", None) or {}).get("properties")) or {}
    given = target_config or {}
    return {
        key: given.get(key, rule.get("default"))
        for key, rule in properties.items()
        if key not in ("namespace", "table") and (key in given or "default" in rule)
    }


def checked_target_options(destination, target_config: dict | None) -> dict:
    # Checked, then worked out: what a destination is made with (make_destination), as
    # checked_read_options is a source's.
    validate_target_config(destination, target_config)
    return target_options(destination, target_config)


def curated_columns(pipeline) -> frozenset[str]:
    # Ferryman's columns beyond _extracted_at that a pipeline writes: `_deleted_at` only under
    # SOFT_DELETE, where it marks a row gone (#450), and the lineage columns it chose (#451).
    soft = {DELETED_AT} if pipeline.delete_strategy == DeleteStrategy.SOFT_DELETE else set()
    return frozenset(soft | {LINEAGE_COLUMNS[c] for c in getattr(pipeline, "lineage_columns", None) or []})


def make_destination(registry, connector: str, target_config: dict | None = None, pipeline=None, run_id=None):
    # The destination a pipeline writes with: made with its target settings, checked first, the
    # columns of Ferryman's own it writes, and the run writing them. pipeline: anything with its
    # delete_strategy and lineage_columns; None for a destination that writes nothing (a check).
    options = checked_target_options(registry.destination_type(connector), target_config)
    return registry.get_destination(
        connector,
        target_options=options,
        curated_columns=curated_columns(pipeline) if pipeline is not None else frozenset(),
        run_id=str(run_id) if run_id is not None else None,
    )


def effective_namespace(connector, config: dict, override: str | None = None) -> str | None:
    # The namespace a pipeline reads from or writes to: its own choice, else the connection's,
    # else the connector's default; None for a connector with no namespace. The one rule, for
    # the executor, the collision check, the "taken tables" matching and what the UI shows.
    key = getattr(connector, "namespace_key", None)
    if key is None:
        return None
    return override or config.get(key) or connector.default_namespace


def effective_target(destination, config: dict, target_config: dict | None, stream: str):
    # (namespace, table) a pipeline writes to, and the stream's name for the table unless the
    # pipeline names one.
    target = target_config or {}
    table = target.get("table") or destination.default_table(stream, target_options(destination, target_config))
    return effective_namespace(destination, config, target.get("namespace")), table


def database_of(connector, config: dict, exact: bool = False) -> tuple | None:
    # Which database a connection reaches, as far as its settings say: two connections that give
    # the same values (case and surrounding spaces aside, defaults filled in) reach the same tables.
    # An address and a name for it, or two names for one server, are not matched. None when the
    # connector declares no database_settings. Folding case over-matches, which only refuses a
    # place; exact, for telling whether an edit moves a pipeline, trims and folds only the host
    # (the first setting) and keeps the rest as given: a database name may differ only in case or
    # spaces, and libpq is handed it as it is.
    if not connector.database_settings:
        return None
    values = [config.get(key) or default for key, default in connector.database_settings.items()]
    return (
        connector.name,
        *((v.strip().lower() if i == 0 or not exact else v) if isinstance(v, str) else v for i, v in enumerate(values)),
    )


def check_name_lengths(destination, namespace: str | None, table: str) -> None:
    # Postgres cuts an identifier at 63 bytes without saying so, so two long names that share
    # their first 63 would land in one table: checked in bytes, as it counts them. SQL Server
    # refuses one past 128 characters, at the first run: checked in UTF-16 units, as nvarchar
    # counts them (an emoji is two).
    label = (getattr(destination, "namespace_label", "") or "namespace").lower()
    for what, name in (("table", table), (label, namespace)):
        if name is not None:
            _check_name_length(destination, what, name)


def check_column_names(destination, columns) -> None:
    # The same limits for the columns a run copies. Postgres cut a longer name when it made the
    # table, and the values, staged under the whole name, were stored as NULL; the next run
    # then tried to add the column again. Unlike the table's name this is checked on every
    # run: a source can grow a long column later.
    for name in columns:
        _check_name_length(destination, "column", destination.column_name(name))
    problems = destination.name_problems(columns)
    if problems:
        raise PipelineConfigError("; ".join(problems))


def _check_name_length(destination, what: str, name: str) -> None:
    for unit, limit, size_of in (
        ("bytes", getattr(destination, "max_name_bytes", None), lambda n: len(n.encode("utf-8"))),
        ("characters", getattr(destination, "max_name_chars", None), lambda n: len(n.encode("utf-16-le")) // 2),
    ):
        if limit is None:
            continue
        size = size_of(name)
        if size > limit:
            shown = name if len(name) <= 30 else f"{name[:30]}…"
            raise PipelineConfigError(f"The {what} name '{shown}' is {size} {unit}; {destination.name} allows {limit}.")


def check_target_table(destination, table: str) -> None:
    # A name the destination's target_schema refuses (a Delta table's folder), checked on the
    # name a pipeline actually writes, its stream's by default: validate_target_config only sees
    # a table the pipeline names.
    rule = ((getattr(destination, "target_schema", None) or {}).get("properties") or {}).get("table")
    if not rule:
        return
    try:
        jsonschema.validate(instance=table, schema=rule)
    except jsonschema.ValidationError:
        shown = table if len(table) <= 30 else f"{table[:30]}…"
        hint = rule.get("x-pattern-hint") or "the destination doesn't take it"
        raise PipelineConfigError(f"The table name '{shown}' can't be used: {hint}") from None


def effective_source(source, config: dict, read_config: dict | None, stream: str):
    # (namespace, table) a pipeline reads from, the table as the source reads it (stream_place).
    return effective_namespace(source, config, (read_config or {}).get("namespace")), source.stream_place(stream)


def validate_row_cap(pipeline, source: BaseSource | type[BaseSource]) -> None:
    # A cap on the rows one run reads is a pass that spans runs, each carrying on from where the
    # last stopped: only an INCREMENTAL read has a position to carry on from, and only a source
    # that reads in (cursor, key) order can stop at a row count and resume.
    # A source's own cap (a folder's files_per_run) is a read setting, held to the same rule.
    # Settings that aren't a mapping are checked_read_options' to refuse.
    options = (pipeline.read_config or {}).get("options") or {}
    problem = source.part_problem(pipeline.read_strategy, options) if isinstance(options, dict) else None
    if problem:
        raise PipelineConfigError(problem)
    cap = getattr(pipeline, "max_rows_per_run", None)
    if cap is None:
        return
    if cap < 1:
        raise PipelineConfigError("max_rows_per_run must be at least 1")
    if pipeline.read_strategy != ReadStrategy.INCREMENTAL:
        raise PipelineConfigError(
            f"max_rows_per_run caps an INCREMENTAL read; a {pipeline.read_strategy.value} pipeline reads "
            f"everything it needs in one run"
        )
    problem = source.row_cap_problem(((pipeline.read_config or {}).get("options")) or {})
    if problem:
        raise PipelineConfigError(problem)


def validate_capabilities(
    pipeline, source: BaseSource | type[BaseSource], destination: BaseDestination | type[BaseDestination]
) -> None:
    if pipeline.read_strategy not in source.supported_strategies:
        raise PipelineConfigError(
            f"Source does not support read_strategy {pipeline.read_strategy.value}; "
            f"supports {[s.value for s in source.supported_strategies]}"
        )
    if pipeline.write_mode not in destination.supported_write_modes:
        raise PipelineConfigError(
            f"Destination does not support write_mode {pipeline.write_mode.value}; "
            f"supports {[w.value for w in destination.supported_write_modes]}"
        )
    if pipeline.delete_strategy not in destination.supported_delete_strategies:
        raise PipelineConfigError(
            f"Destination does not support delete_strategy {pipeline.delete_strategy.value}; "
            f"supports {[d.value for d in destination.supported_delete_strategies]}"
        )
    if pipeline.read_strategy in CHANGE_READS and pipeline.write_mode != WriteMode.MERGE:
        raise PipelineConfigError(
            f"{pipeline.read_strategy.value} pipelines require write_mode MERGE, got {pipeline.write_mode.value}"
        )
    if (
        pipeline.read_strategy in CHANGE_READS
        and not source.change_read_deletes
        and pipeline.delete_strategy != DeleteStrategy.IGNORE
    ):
        raise PipelineConfigError(
            f"delete_strategy {pipeline.delete_strategy.value} can't be used with {pipeline.read_strategy.value} on "
            f"{source.display_name or source.name}: its changes never include a delete. Use IGNORE, or FULL_LOAD"
        )
    # A primary key is always required: every write mode dedups on it (MERGE upserts;
    # APPEND/REPLACE skip existing keys) so reprocessing never produces duplicate rows.
    if not pipeline.primary_key_columns:
        raise PipelineConfigError("primary_key_columns is required (non-empty) for all pipelines")
    pk = pipeline.primary_key_columns
    repeated = sorted({c for c in pk if pk.count(c) > 1})
    if repeated:
        raise PipelineConfigError(f"primary_key_columns lists a column more than once: {repeated}")
    # REPLACE replaces the whole table with the staged set, so it needs a complete
    # snapshot — only FULL_LOAD provides one. With a partial set (INCREMENTAL) it
    # would discard every unchanged row.
    if pipeline.write_mode == WriteMode.REPLACE and pipeline.read_strategy != ReadStrategy.FULL_LOAD:
        raise PipelineConfigError(
            f"write_mode REPLACE requires read_strategy FULL_LOAD, got {pipeline.read_strategy.value}"
        )
    # Snapshot HARD_DELETE deletes rows absent from staging, which is only correct
    # when staging is the complete current set (FULL_LOAD) or an explicit change
    # stream (CDC, CHANGE_TRACKING). With INCREMENTAL it would delete every unchanged row.
    if pipeline.delete_strategy == DeleteStrategy.HARD_DELETE and pipeline.read_strategy not in (
        {ReadStrategy.FULL_LOAD} | CHANGE_READS
    ):
        raise PipelineConfigError(
            f"delete_strategy HARD_DELETE requires read_strategy FULL_LOAD, CDC or CHANGE_TRACKING, "
            f"got {pipeline.read_strategy.value}"
        )
    # SOFT_DELETE marks a row deleted from absence in a complete snapshot, or from a change
    # read's deletes — the same reason HARD_DELETE cannot run on INCREMENTAL.
    if pipeline.delete_strategy == DeleteStrategy.SOFT_DELETE:
        if pipeline.read_strategy not in {ReadStrategy.FULL_LOAD} | CHANGE_READS:
            raise PipelineConfigError(
                f"delete_strategy SOFT_DELETE requires read_strategy FULL_LOAD, CDC or CHANGE_TRACKING, "
                f"got {pipeline.read_strategy.value}"
            )
        # REPLACE truncates the marker history away; APPEND's DO NOTHING could never clear
        # a returning row's marker. Only MERGE's DO UPDATE can.
        if pipeline.write_mode != WriteMode.MERGE:
            raise PipelineConfigError(
                f"delete_strategy SOFT_DELETE requires write_mode MERGE, got {pipeline.write_mode.value}"
            )


def accepted_key(pipeline) -> dict | None:
    # The pipeline's record that somebody accepted its key unproved (#580), while it still covers
    # the key: {"kind", "columns", "by", "at"}. Accepted for those columns alone, so another key
    # is one nobody has accepted.
    record = getattr(pipeline, "unverified_key", None)
    if not record or sorted(record.get("columns") or []) != sorted(pipeline.primary_key_columns):
        return None
    return record


def validate_key_acceptance(pipeline, source: BaseSource | type[BaseSource]) -> None:
    # What an accepted key can't be used with, from the pipeline's settings alone: checked by the
    # API on create, edit and pre-flight and by every run before it connects.
    if accepted_key(pipeline) is None:
        return
    if not source.declares_keys:
        raise PipelineConfigError(
            f"{source.display_name or source.name} declares no keys to check a pipeline's key against, "
            f"so there is no unverified key to accept"
        )
    if pipeline.read_strategy in CHANGE_READS:
        # A delete event carries only the key the table declares, so a key outside it stages
        # deletes that match no row; and a change read has no moment when two rows with one key
        # are seen together.
        raise PipelineConfigError(
            f"{pipeline.read_strategy.value} needs a key the source table declares; a key accepted without "
            f"that proof can be read only with FULL_LOAD or INCREMENTAL"
        )
    if getattr(pipeline, "max_rows_per_run", None):
        # A capped read carries on strictly after the last row's (cursor, key): of two rows that
        # share both, the second is past the cap in one run and behind the position in the next,
        # so it would be skipped for good and never seen beside the first.
        raise PipelineConfigError(
            "Rows per run needs a key the source table declares: with a key accepted without that proof, "
            "two rows that share it could fall either side of a run's end, and the second would never be read. "
            "Leave Rows per run empty"
        )


def declared_keys(source: BaseSource, schema: SourceSchema, stream: str) -> list[list[str]] | None:
    # The keys of the stream that identify one row and that the source vouches for: its unique
    # keys whose columns are all NOT NULL (a unique index over a nullable column admits any
    # number of NULLs), the primary key first. None for what isn't a table (a view).
    keys = source.unique_keys(stream)
    if keys is None:
        return None
    return [key for key in keys if all(c in schema.not_null for c in key)]


def validate_source_primary_key(pipeline, source: BaseSource, schema: SourceSchema) -> None:
    # Runs after connect()/discover() (unlike validate_capabilities) because it needs the
    # live source. Still pre-flight: no staging table or data yet. Raises
    # PipelineConfigError -> terminal CONFIG_ERROR.
    pk = pipeline.primary_key_columns
    missing = [c for c in pk if c not in schema.columns]
    if missing:
        raise PipelineConfigError(
            f"primary_key_columns {missing} do not exist in source {pipeline.stream} "
            f"(columns: {sorted(schema.columns)})"
        )
    # None => can't structurally verify (a view, or a source that declares no keys).
    unique = source.has_unique_key(pipeline.stream, pk)
    # A unique index over nullable columns admits any number of NULLs, so it doesn't prove
    # uniqueness, and the final table's primary key can't store NULL. Views report every
    # column nullable.
    nullable = [c for c in pk if c not in schema.not_null]
    if source.declares_keys:
        if unique is not True or nullable:
            _require_accepted_key(pipeline, source, schema, unique, nullable)
    elif unique is False:
        raise PipelineConfigError(
            f"Source {pipeline.stream} has no unique key covering primary_key_columns "
            f"{pk}; dedup-on-PK would silently collapse distinct rows. Declare a "
            f"PRIMARY KEY/UNIQUE constraint or correct primary_key_columns."
        )
    elif unique is True and nullable:
        raise PipelineConfigError(
            f"primary_key_columns {nullable} of {pipeline.stream} allow NULL; a unique "
            f"index there does not make the key unique, and the destination primary key "
            f"cannot hold NULL. Declare them NOT NULL or choose other key columns."
        )
    if pipeline.read_strategy == ReadStrategy.CDC:
        # A DELETE event carries only the replica-identity columns, so a PK outside them
        # stages deletes that match no row: they are dropped silently and the run succeeds.
        identity = source.replica_identity_columns(pipeline.stream)
        if identity is not None and not set(pk) <= identity:
            raise PipelineConfigError(
                f"CDC primary_key_columns {pk} are not covered by the replica identity of "
                f"{pipeline.stream} ({sorted(identity) or 'none'}), so deletes could not be "
                f"applied. A deferrable key and an index's INCLUDE columns are not part of it. Set "
                f"REPLICA IDENTITY FULL (or USING INDEX on a unique index over {pk}), or use the "
                f"table's replica-identity key as primary_key_columns."
            )
    # Change tracking reports a deleted row by the table's primary key alone. A table without one
    # can't be tracked at all, which its prerequisites say.
    key = schema.primary_key
    if pipeline.read_strategy == ReadStrategy.CHANGE_TRACKING and key and not set(pk) <= set(key):
        raise PipelineConfigError(
            f"CHANGE_TRACKING primary_key_columns {pk} must be columns of the primary key of "
            f"{pipeline.stream} ({', '.join(key)}): change tracking reports a deleted row by that "
            f"key alone, so deletes could not be applied. Use the table's primary key."
        )


def _require_accepted_key(pipeline, source: BaseSource, schema: SourceSchema, unique: bool | None, nullable) -> None:
    # A key the source can't prove unique (#580) runs only once somebody accepted it, and in place
    # of a key the table declares only when that person held pipelines:override_key (the API
    # records which, UnverifiedKey). The run then fails on two rows with one key (worker/seen_keys).
    pk = pipeline.primary_key_columns
    if unique is None:
        why = "it is a view, which declares no key"
    elif unique:
        why = f"{nullable} allow NULL, and a unique index admits any number of NULLs"
    else:
        why = "no PRIMARY KEY or UNIQUE constraint covers them"
    if pipeline.read_strategy in CHANGE_READS:
        raise PipelineConfigError(
            f"{pipeline.read_strategy.value} needs a key {pipeline.stream} declares, and primary_key_columns {pk} "
            f"are not one: {why}. Use a key the table declares, or read it with FULL_LOAD or INCREMENTAL."
        )
    accepted = accepted_key(pipeline)
    if accepted is None:
        raise PipelineConfigError(
            f"Ferryman can't check that primary_key_columns {pk} identify one row of {pipeline.stream}: {why}. "
            f"Rows that share a key would be merged into one. Accept the unverified key in the pipeline's "
            f"settings, or use a key the table declares."
        )
    declared = declared_keys(source, schema, pipeline.stream)
    if declared and accepted.get("kind") != UnverifiedKey.REPLACES_SOURCE_KEY.value:
        raise PipelineConfigError(
            f"{pipeline.stream} declares a key ({', '.join(declared[0])}), and primary_key_columns {pk} are not "
            f"one it can vouch for: {why}. Using them in its place needs the pipelines:override_key permission: "
            f"someone who holds it must accept the key in the pipeline's settings."
        )


def chosen_columns(read_config: dict | None) -> list[str] | None:
    # The source columns a pipeline copies (#210); None for every one the source has, a column it
    # adds later included.
    return (read_config or {}).get("columns")


def validate_chosen_columns(read_config: dict | None, read_strategy, primary_key: list[str]) -> None:
    # A pipeline that names its columns copies only those, but never without its key, which every
    # write dedups on, nor an INCREMENTAL one without its cursor, which moves its watermark.
    columns = chosen_columns(read_config)
    if columns is None:
        return
    if not isinstance(columns, list) or not columns or not all(isinstance(c, str) and c for c in columns):
        raise PipelineConfigError("read_config.columns must be a non-empty list of column names")
    read_config = cast(dict, read_config)
    options = read_config.get("options")
    # Options that aren't an object are refused by the read-options check, not here.
    if isinstance(options, dict) and options.get("json_columns") == "payload":
        # Each row is one JSON object in one column: leaving that out would copy only which file
        # the row came from.
        raise PipelineConfigError("A pipeline reading each JSON row whole, as one payload column, copies every column")
    if len(set(columns)) != len(columns):
        raise PipelineConfigError("read_config.columns names a column more than once")
    key = [c for c in primary_key if c not in columns]
    if key:
        raise PipelineConfigError(f"The primary key column {key[0]} is always copied: it can't be left out")
    cursor = read_config.get("cursor_column") if read_strategy == ReadStrategy.INCREMENTAL else None
    if cursor and cursor not in columns:
        raise PipelineConfigError(f"The cursor column {cursor} is always copied: it can't be left out")


def chosen_columns_problem(pipeline, schema: SourceSchema) -> str | None:
    # Setting a pipeline up: a column chosen that the source doesn't have. A run takes the chosen
    # columns the source still has, as it keeps going when a column leaves the source.
    missing = [c for c in chosen_columns(pipeline.read_config) or [] if c not in schema.columns]
    if missing:
        return f"{pipeline.stream} has no column {missing[0]}"
    return None


def validate_source_stream(pipeline, source: BaseSource, schema: SourceSchema) -> None:
    # Every check that needs the live source, in one place: the worker runs it before any
    # staging table is created, and /pipelines/validate runs it so the wizard's pre-flight
    # reports what the first run would otherwise fail on.
    if not schema.columns:
        raise PipelineConfigError(f"source stream {pipeline.stream!r} not found or has no columns")
    cursor_column = (
        (pipeline.read_config or {}).get("cursor_column")
        if pipeline.read_strategy == ReadStrategy.INCREMENTAL
        else None
    )
    if cursor_column is not None and cursor_column not in schema.columns:
        # Never extracted, so the watermark would stay unset and every run would silently
        # re-read the whole table.
        raise PipelineConfigError(
            f"cursor_column {cursor_column!r} does not exist in source "
            f"{pipeline.stream!r} (columns: {sorted(schema.columns)})"
        )
    if cursor_column is not None and schema.cursor_columns == []:
        raise PipelineConfigError(f"{pipeline.stream!r} can't be read incrementally: read it with FULL_LOAD")
    if cursor_column is not None and schema.cursor_columns is not None and cursor_column not in schema.cursor_columns:
        raise PipelineConfigError(
            f"{pipeline.stream!r} can be read incrementally only by {', '.join(schema.cursor_columns)}, "
            f"not {cursor_column!r}"
        )
    validate_source_primary_key(pipeline, source, schema)
    if pipeline.read_strategy in CHANGE_READS:
        problems = list(source.cdc_prerequisite_problems(pipeline.stream))
        if problems:
            raise PipelineConfigError("; ".join(problems))
