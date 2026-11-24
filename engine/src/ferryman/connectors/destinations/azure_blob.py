import itertools
import json
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from decimal import ROUND_HALF_UP, Context, Decimal
from pathlib import Path
from typing import cast

from ferryman import cloud
from ferryman.connectors import local_staging
from ferryman.connectors.base import (
    ALWAYS_CURATED,
    CURATED,
    FIRST_SEEN_AT,
    NOT_CHECKED,
    RUN_ID,
    AccessCheck,
    BaseDestination,
    CatalogColumn,
    SchemaChanges,
    SourceSchema,
    TableDescription,
    WriteResult,
    data_loss,
    fraction_digits,
    refuse_lineage_type,
)
from ferryman.connectors.blob import (
    _DELTA_LOG,
    _BlobService,
    _delta_reason,
    _Refused,
    delta_options,
    parse_account,
    parse_sas,
)
from ferryman.connectors.endpoints import check_endpoint
from ferryman.enums import DataLossKind, DeleteStrategy, TypeChangePolicy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.records import Record

_STAGING_PREFIX = "_dr_staging_"
# Where each run stages its rows: a local Delta table of its own, under the worker's temp
# directory (TMPDIR).
_STAGING_ROOT = "ferryman-staging"

_CURATED_TS = "_extracted_at"
_CURATED_DELETED = "_deleted_at"
# How many blob names the catalog lists in a container to find its Delta tables, as the Blob
# Storage source's folder picker does: a container can hold millions of files.

# A rebuild's markers, in the column's Delta metadata: committed with the rewrite that makes the
# column, so a run that dies after it still finds them. An empty value is no marker.
# The product's old name: these values are stored on users' tables, so renaming them would hide
# a rebuild in progress.
_MARK = "dataroute"
_REFILLING = "DataRoute: refilling"
_KEPT = "DataRoute: kept"

# A table is a folder: segments of letters, digits, '.', '_' and '-', none starting with '.'
# or '_' (which the Blob Storage source skips as hidden, and _delta_log among them). Anything
# wider would need percent-encoding in the table's URI, which delta-rs and readers apply
# differently.
_FOLDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*")
_MAX_FOLDER = 1024

_WIDE = Context(prec=80)
_INT_RANK = {"int8": 0, "int16": 1, "int32": 2, "int64": 3}
_INT_DIGITS = {"int8": 3, "int16": 5, "int32": 10, "int64": 19}


def _lineage_types():
    # The lineage columns' types (#451): the run's uuid as text, and a time as _extracted_at's.
    import pyarrow as pa

    return {RUN_ID: pa.string(), FIRST_SEEN_AT: pa.timestamp("us", "UTC")}


def _q(name: str) -> str:
    # A DataFusion identifier: double-quoted, a " written twice.
    return '"' + name.replace('"', '""') + '"'


def _delta_type(pg_type: str):
    # The Delta (Arrow) type a source column, named in canonical Postgres types, is written as.
    # Anything without an equivalent is a string, and Delta strings have no length.
    import pyarrow as pa

    t = pg_type.strip().lower()
    if t.endswith("[]") or t in ("json", "jsonb"):
        return pa.string()
    if t in ("smallint", "integer", "bigint"):
        return {"smallint": pa.int16(), "integer": pa.int32(), "bigint": pa.int64()}[t]
    if t.startswith(("numeric", "decimal")):
        p = [int(x) for x in re.findall(r"\d+", t)]
        if not p:
            return pa.decimal128(38, 18)
        precision, scale = max(1, min(p[0], 38)), p[1] if len(p) > 1 else 0
        return pa.decimal128(precision, min(scale, precision))
    if t == "real":
        return pa.float32()
    if t == "double precision":
        return pa.float64()
    if t == "boolean":
        return pa.bool_()
    if t == "date":
        return pa.date32()
    if t.startswith("timestamp"):
        zoned = "with time zone" in t and "without" not in t
        return pa.timestamp("us", "UTC") if zoned else pa.timestamp("us")
    if t == "bytea":
        return pa.binary()
    return pa.string()


def _type_name(t) -> str:
    # An Arrow type by its Delta name, as a run reports a change.
    import pyarrow as pa

    if pa.types.is_decimal(t):
        return f"decimal({t.precision},{t.scale})"
    if pa.types.is_timestamp(t):
        return "timestamp" if t.tz else "timestamp_ntz"
    names = {
        "int8": "byte",
        "int16": "short",
        "int32": "integer",
        "int64": "long",
        "float": "float",
        "double": "double",
        "bool": "boolean",
        "date32[day]": "date",
        "string": "string",
        "large_string": "string",
        "binary": "binary",
        "large_binary": "binary",
    }
    return names.get(str(t), str(t))


def _delta_type_name(t) -> str:
    # A column's type as the table's own Delta schema names it, nested types included (array<long>,
    # map<string,double>, struct<x:timestamp_ntz>), where the Arrow schema would say list<item: int64>.
    from deltalake.schema import ArrayType, MapType, StructType

    if isinstance(t, ArrayType):
        return f"array<{_delta_type_name(t.element_type)}>"
    if isinstance(t, MapType):
        return f"map<{_delta_type_name(t.key_type)},{_delta_type_name(t.value_type)}>"
    if isinstance(t, StructType):
        return "struct<" + ",".join(f"{f.name}:{_delta_type_name(f.type)}" for f in t.fields) + ">"
    return t.type


def _same(a, b) -> bool:
    # Delta reads a string back as large_string and binary as large_binary.
    import pyarrow as pa

    def norm(t):
        if pa.types.is_large_string(t) or pa.types.is_string_view(t):
            return pa.string()
        if pa.types.is_large_binary(t) or pa.types.is_binary_view(t):
            return pa.binary()
        return t

    return norm(a) == norm(b)


def _is_widening(current, target) -> bool:
    # target holds every value of current: the Postgres destination's rules, in Delta's types.
    import pyarrow as pa

    c, t = str(current), str(target)
    if c in _INT_RANK and t in _INT_RANK:
        return _INT_RANK[t] > _INT_RANK[c]
    if c in _INT_RANK and pa.types.is_decimal(target):
        return target.precision - target.scale >= _INT_DIGITS[c]
    if pa.types.is_decimal(current) and pa.types.is_decimal(target):
        return target.precision - target.scale >= current.precision - current.scale and target.scale >= current.scale
    return pa.types.is_float32(current) and pa.types.is_float64(target)


def _value(value, t):
    # A source value as the Python value pyarrow writes into a column of type t.
    import pyarrow as pa

    if value is None:
        return None
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, Decimal):
            return format(value, "f")
        if isinstance(value, (datetime, date, time)):
            # Six fractional digits at most, as always (a time, which Delta has no type for, is
            # a string): a key written so must stay that key, and seven would be another string.
            return value.isoformat()
        if isinstance(value, (list, dict)):
            return json.dumps(value, default=str)
        if isinstance(value, (bytes, bytearray, memoryview)):
            return "0x" + bytes(value).hex()
        return str(value)
    if pa.types.is_decimal(t):
        number = value if isinstance(value, Decimal) else Decimal(str(value))
        # pyarrow refuses a value with more digits than the scale rather than rounding it. The
        # context's precision is wider than a decimal's 38 digits: the default 28 fails a value
        # that fits.
        return number.quantize(Decimal(1).scaleb(-t.scale), rounding=ROUND_HALF_UP, context=_WIDE)
    if pa.types.is_binary(t) or pa.types.is_large_binary(t):
        return bytes(value)
    return value


def _kept_name(column: str, taken: set[str], day: date | None = None) -> str:
    # "<column>_before_<yyyymmdd>", numbered if a rebuild that day already took the name.
    suffix = f"_before_{(day or datetime.now(timezone.utc).date()).strftime('%Y%m%d')}"
    n = 0
    while True:
        n += 1
        name = column + (suffix if n == 1 else f"{suffix}_{n}")
        if name not in taken:
            return name


@contextmanager
def _writing(folder: str):
    # delta-rs's errors as a run's outcome. Another writer's commit first is a retry; any other
    # DeltaError is the table itself, which retrying doesn't change; an OSError is the
    # connection or Storage's refusal. No message may carry the SAS (_delta_reason).
    from deltalake.exceptions import CommitFailedError, DeltaError

    try:
        yield
    except CommitFailedError as exc:
        raise RuntimeError(
            f"Another write to the Delta table {folder} committed first ({_delta_reason(exc)}); the run is tried again"
        ) from None
    except DeltaError as exc:
        raise PipelineConfigError(f"Couldn't write the Delta table {folder}: {_delta_reason(exc)}") from None
    except OSError as exc:
        raise ConnectionError(
            f"Could not reach the Delta table {folder} on Azure Storage: {_delta_reason(exc)}"
        ) from None


class _Feed:
    # Batches for delta-rs to consume. An exception raised inside them reaches Python again as
    # a DeltaError holding its traceback, so it is kept here and raised in its own right.
    def __init__(self, schema, batches):
        import pyarrow as pa

        self.failure: BaseException | None = None
        self.rows = 0

        def guarded():
            try:
                for batch in batches:
                    self.rows += batch.num_rows
                    yield batch
            except Exception as exc:
                self.failure = exc
                raise

        self.reader = pa.RecordBatchReader.from_batches(schema, guarded())

    @contextmanager
    def raising(self):
        try:
            yield
        except Exception:
            if self.failure is not None:
                raise self.failure from None
            raise


@dataclass
class _Stage:
    # A run's staging table: a local Delta table, typed as the final table's columns.
    path: Path
    columns: dict  # business column -> Arrow type
    lock: int  # an open file holding the directory's flock until the run lets it go
    seq: itertools.count = field(default_factory=lambda: itertools.count(1))


class AzureBlobDestination(BaseDestination):
    name = "azureblob"
    display_name = "Azure Blob Storage"
    supported_write_modes = [WriteMode.APPEND, WriteMode.MERGE, WriteMode.REPLACE]
    supported_delete_strategies = [
        DeleteStrategy.IGNORE,
        DeleteStrategy.HARD_DELETE,
        DeleteStrategy.SOFT_DELETE,
    ]
    database_settings = {"account": None}
    namespace_key = "container"
    namespace_label = "Container"
    namespace_separator = "/"
    cloud_database = cloud.AZURE_BLOB
    cloud_replaces = ("sas_token",)
    cloud_needs = {
        cloud.AZURE: "The app needs the Storage Blob Data Contributor role on the storage account or the container.",
    }
    target_schema = {
        "type": "object",
        "properties": {
            "namespace": {
                "type": "string",
                "title": "Container",
                "minLength": 3,
                "maxLength": 63,
                "pattern": "^[a-z0-9]+(-[a-z0-9]+)*$",
                "examples": ["lake"],
                "description": "Container the table is written to, when the connection doesn't set one.",
            },
            "table": {
                "type": "string",
                "title": "Folder",
                "minLength": 1,
                "maxLength": _MAX_FOLDER,
                "pattern": f"^{_FOLDER.pattern}$",
                "examples": ["sales/orders"],
                "x-default-from": "source.stream",
                "x-pattern-hint": (
                    "use letters, digits, '.', '_' and '-', each folder starting with a letter or digit, "
                    "separated by '/'."
                ),
                "description": "Folder the Delta table is written to, such as sales/orders. Defaults to the source table's name.",
            },
        },
        "additionalProperties": False,
    }
    config_schema = {
        "type": "object",
        "properties": {
            "account": {
                "type": "string",
                "title": "Storage account",
                "pattern": cloud.STORAGE_ACCOUNT.pattern,
                "examples": ["contosodata"],
                "description": "The storage account's name: tables are written to <name>.blob.core.windows.net.",
            },
            "container": {
                "type": "string",
                "title": "Container",
                "minLength": 3,
                "maxLength": 63,
                "pattern": "^[a-z0-9]+(-[a-z0-9]+)*$",
                "examples": ["lake"],
                "description": "The container to write tables to. Leave blank to choose one per pipeline.",
            },
            "sas_token": {
                "type": "string",
                "title": "SAS token",
                "x-secret": True,
                "description": (
                    "A shared access signature with Read, Add, Create, Write and List permissions, and Delete to "
                    "drop a table with its pipeline, from sv= to sig=; for a SAS on one container, set Container "
                    "too. Stored encrypted; never returned."
                ),
                "x-width": "full",
            },
        },
        "required": ["account"],
        "additionalProperties": False,
    }

    def __init__(self) -> None:
        self._service: _BlobService = cast(_BlobService, None)  # set by connect()
        self._account: str | None = None
        self._sas: str | None = None
        self._container: str | None = None
        self._stages: dict[str, _Stage] = {}
        self._canceled = False

    @classmethod
    def lossy_columns(cls, columns: dict[str, str], key: list[str]) -> list[dict]:
        # A timestamp keeps microseconds, and so does a time, written as a string of six digits at
        # most (_value); a numeric whose scale is past its decimal's (an unbounded one becomes
        # decimal(38,18)) is rounded half away from zero.
        import pyarrow as pa

        out = []
        for name, src_type in columns.items():
            t = _delta_type(src_type)
            if pa.types.is_decimal(t):
                digits = [int(x) for x in re.findall(r"\d+", src_type)]
                if not digits or (len(digits) > 1 and digits[1] > t.scale):
                    out.append(data_loss(name, DataLossKind.NUMERIC_ROUNDED, src_type, _type_name(t), name in key))
            elif pa.types.is_timestamp(t) or pa.types.is_string(t):
                given = fraction_digits(src_type)
                if given is not None and given > 6:
                    out.append(data_loss(name, DataLossKind.FRACTION_CUT, src_type, _type_name(t), name in key))
        return out

    def access_checks(self) -> list[AccessCheck]:
        # connect() lists the container, which shows it may be read. Nothing says whether a
        # credential may write short of writing, which a check never does.
        return [
            AccessCheck(
                "May write to the container",
                NOT_CHECKED,
                "Storage can't be asked whether a credential may write without writing.",
            )
        ]

    def connect(self, config: dict) -> None:
        account, sas = parse_account(config), parse_sas(config)
        # Not pinned beyond this client: delta-rs makes its own connections to the account's
        # blob host, as it does for the source's reads.
        endpoint = check_endpoint(f"{account}.blob.core.windows.net", 443, destination=True)
        self._account, self._sas = account, sas
        self._container = config.get("container") or None
        self._service = _BlobService(
            account, endpoint.address, sas=sas, token=self.cloud_token, renew=self.renew_cloud_token
        )
        # Signs in now, so a wrong token, SAS or container fails the connection's Test.
        self._service.probe(self._container)

    def list_namespaces(self) -> list[str]:
        if self._container:
            return [self._container]
        try:
            return sorted(self._service.containers())
        except _Refused as exc:
            if exc.status == 403:
                raise _Refused(
                    f"{exc}. This sign-in can't list the account's containers: set Container on the connection", 403
                ) from exc
            raise

    def describe_table(self, namespace: str, table: str) -> TableDescription | None:
        found = self._catalog_table(namespace, table.strip("/"))
        if found is None:
            return None
        fields = found.schema().fields
        # A Delta table has no primary key: the pipeline's key is Ferryman's, not the table's.
        return TableDescription(
            columns=[CatalogColumn(name=f.name, type=_delta_type_name(f.type), nullable=f.nullable) for f in fields],
            key=[],
        )

    def _catalog_table(self, container: str, folder: str):
        from deltalake import DeltaTable
        from deltalake.exceptions import DeltaError, TableNotFoundError

        uri, options = self._location(folder, container)
        try:
            return DeltaTable(uri, storage_options=options, without_files=True)
        except TableNotFoundError:
            return None
        except DeltaError as exc:
            raise PipelineConfigError(f"Couldn't read the Delta table {folder}: {_delta_reason(exc)}") from None
        except OSError as exc:
            raise ConnectionError(
                f"Could not reach the Delta table {folder} on Azure Storage: {_delta_reason(exc)}"
            ) from None

    # Where a table lives and how delta-rs signs in to it; the tests point it at an emulator. The
    # catalog names its container; a write takes the connection's.
    def _location(self, folder: str, container: str | None = None) -> tuple[str, dict]:
        return f"az://{container or self._require_container()}/{folder}", delta_options(
            cast(str, self._account), self._sas, self.cloud_token, "Delta writer"
        )

    def _require_container(self) -> str:
        if not self._container:
            raise PipelineConfigError("Pick a container: the connection doesn't set one, and neither does the pipeline")
        return self._container

    @staticmethod
    def _folder(stream: str) -> str:
        folder = stream.strip("/")
        if len(folder) > _MAX_FOLDER or not _FOLDER.fullmatch(folder):
            raise PipelineConfigError(
                f"{stream!r} can't be a Delta table's folder: use letters, digits, '.', '_' and '-', each folder "
                f"starting with a letter or digit, separated by '/'"
            )
        return folder

    def _table(self, folder: str):
        from deltalake import DeltaTable
        from deltalake.exceptions import TableNotFoundError

        uri, options = self._location(folder)
        try:
            return DeltaTable(uri, storage_options=options)
        except TableNotFoundError:
            return None

    def _check_free(self, container: str, folder: str) -> None:
        # A new table goes only where nothing else is: not inside another Delta table (its
        # partition folders), and not into a folder of other files.
        parts = folder.split("/")
        for depth in range(len(parts)):
            above = "/".join(parts[:depth])
            if self._service.has_blobs(container, f"{above}/{_DELTA_LOG}" if above else _DELTA_LOG):
                where = f"the Delta table {above}" if above else "the Delta table at the top of the container"
                raise PipelineConfigError(f"{folder} is inside {where}: write to a folder of its own")
        if self._service.has_blobs(container, f"{folder}/"):
            raise PipelineConfigError(f"{folder} holds files that aren't a Delta table: write to an empty folder")

    def prepare_staging_table(
        self,
        staging_table: str,
        stream: str,
        current_schema: SourceSchema,
        primary_key_columns: list[str],
        type_change: TypeChangePolicy = TypeChangePolicy.STOP,
    ) -> SchemaChanges:
        import pyarrow as pa

        for column in current_schema.columns:
            if column.startswith("_dr_"):
                raise PipelineConfigError(
                    f"source has a column named {column}; the _dr_ prefix is reserved for Ferryman's staging columns"
                )
        for curated in self.reserved_columns():
            if curated in current_schema.columns:
                raise PipelineConfigError(
                    f"source has a column named {curated}, which collides with a curated "
                    f"column Ferryman writes to the final table"
                )
        folder = self._folder(stream)
        container = self._require_container()
        pk = primary_key_columns
        with _writing(folder):
            table = self._table(folder)
            if table is None:
                self._check_free(container, folder)
                fields = [
                    pa.field(name, _delta_type(t), nullable=name not in pk)
                    for name, t in current_schema.columns.items()
                ] + [pa.field(_CURATED_TS, pa.timestamp("us", "UTC"), nullable=False)]
                if _CURATED_DELETED in self.curated_columns:
                    fields.append(pa.field(_CURATED_DELETED, pa.timestamp("us", "UTC")))
                fields += [pa.field(n, t) for n, t in _lineage_types().items() if n in self.curated_columns]
                from deltalake import DeltaTable

                uri, options = self._location(folder)
                DeltaTable.create(uri, schema=pa.schema(fields), storage_options=options)
                changes = SchemaChanges()
                final = {f.name: f.type for f in fields}
            else:
                changes, final = self._reconcile(folder, table, current_schema, pk, type_change)
        self._stage(staging_table, {c: final[c] for c in current_schema.columns})
        return changes

    def _reconcile(self, folder, table, source_schema: SourceSchema, pk, type_change):
        import pyarrow as pa

        existing = list(pa.schema(table.schema().to_arrow()))
        by_name = {f.name: f for f in existing}
        for n, t in _lineage_types().items():
            if n in self.curated_columns and n in by_name:
                refuse_lineage_type(folder, n, _type_name(by_name[n].type), _type_name(t))
        for name in pk:
            if name not in by_name:
                raise PipelineConfigError(
                    f"{folder} has no column {name}, which is part of the pipeline's key: its rows have no value "
                    f"for it. Write to a new folder, or key the pipeline on the table's columns."
                )
        changes: list[dict] = []
        # The table's columns as they will be: (field, the current column its values come from,
        # cast to the field's type, or None for an empty one).
        plan = [(f, f.name) for f in existing]
        added = []
        rewrite = False
        for name, src_type in source_schema.columns.items():
            target = _delta_type(src_type)
            current = by_name.get(name)
            if current is None:
                added.append(pa.field(name, target))
                changes.append({"column": name, "change": "added", "to": _type_name(target)})
                continue
            if _same(current.type, target) or _is_widening(target, current.type):
                # The same, or a narrower source type: the wider column holds every value.
                continue
            if _is_widening(current.type, target):
                plan = [(f.with_type(target), src) if f.name == name else (f, src) for f, src in plan]
                rewrite = True
                changes.append(
                    {
                        "column": name,
                        "change": "widened",
                        "from": _type_name(current.type),
                        "to": _type_name(target),
                    }
                )
                continue
            change, plan, new = self._rebuild(folder, table, name, current, target, pk, type_change, plan, by_name)
            changes.append(change)
            added += new
            rewrite = True

        # A table something else made (Spark, Databricks) has neither curated column. Added
        # here, as the other destinations add them, and nullable, for the rows it already has:
        # without them delta-rs dropped _extracted_at from a merge without a word, and
        # SOFT_DELETE failed on "No field named t._deleted_at" (#256). Not a schema change of
        # the source's, so not among `changes`. _deleted_at only for a pipeline that
        # soft-deletes (#450).
        stamp = pa.timestamp("us", "UTC")
        written = [_CURATED_TS] + ([_CURATED_DELETED] if _CURATED_DELETED in self.curated_columns else [])
        added += [pa.field(name, stamp) for name in written if name not in by_name]
        # The lineage columns it chose (#451), NULL in the rows already there.
        added += [pa.field(n, t) for n, t in _lineage_types().items() if n in self.curated_columns and n not in by_name]

        # Key columns are made NOT NULL and the rest nullable: one that left the key with an edit
        # takes empty values again, or a row without it fails the write (#133). A rewrite carries it
        # in its schema; otherwise only the table's metadata changes.
        # Ferryman's own two keep theirs; a lineage name may be a source column's (review of #453).
        loosen = {f.name for f, _ in plan if not f.nullable and f.name not in pk and f.name not in ALWAYS_CURATED}
        plan = [(f.with_nullable(True), src) if f.name in loosen else (f, src) for f, src in plan]
        if rewrite:
            self._rewrite(folder, table, [*plan, *((f, None) for f in added)])
        else:
            for name in sorted(loosen):
                table.alter.drop_column_not_null(name)
            if added:
                from deltalake import Field

                table.alter.add_columns([Field.from_arrow(f) for f in added])

        fields = [f for f, _ in plan] + added
        marks = {f.name: (f.metadata or {}).get(_MARK.encode(), b"").decode() for f in fields}
        refill = [c for c in source_schema.columns if marks.get(c, "").startswith(_REFILLING)]
        not_in_source = [
            f.name
            for f in fields
            if f.name not in source_schema.columns
            and f.name not in CURATED
            and not marks.get(f.name, "").startswith(_KEPT)
        ]
        not_written = self.not_written({f.name for f in fields}, source_schema.columns)
        return SchemaChanges(changes=changes, refill=refill, not_in_source=not_in_source, not_written=not_written), {
            f.name: f.type for f in fields
        }

    def _rebuild(self, folder, table, name, current, target, pk, type_change, plan, by_name):
        import pyarrow as pa

        cur, new = _type_name(current.type), _type_name(target)
        if type_change != TypeChangePolicy.REBUILD:
            raise PipelineConfigError(
                f"Incompatible type change for {folder}.{name}: {cur} -> {new} (not a safe widening). Change the "
                f"destination column yourself, or set the pipeline to rebuild the column when its type changes."
            )
        if name in pk:
            raise PipelineConfigError(
                f"Incompatible type change for {folder}.{name}: {cur} -> {new}. It is part of the primary key, "
                f"which a rebuild never changes: change the destination column yourself."
            )
        if self._converts(table, name, current.type, target):
            plan = [(f.with_type(target), src) if f.name == name else (f, src) for f, src in plan]
            return {"column": name, "change": "converted", "from": cur, "to": new}, plan, []
        kept = _kept_name(name, set(by_name) | {f.name for f, _ in plan} | set(CURATED))
        meta = {_MARK: f"{_KEPT}: the values of {name} before its type changed from {cur} to {new}."}
        plan = [(f.with_name(kept).with_metadata(meta), src) if f.name == name else (f, src) for f, src in plan]
        refilling = pa.field(
            name,
            target,
            metadata={
                _MARK: f"{_REFILLING} from the source after its type changed; cleared by the next run that fills it.",
            },
        )
        return {"column": name, "change": "kept_as", "from": cur, "to": new, "kept_as": kept}, plan, [refilling]

    @staticmethod
    def _converts(table, name: str, current, target) -> bool:
        # Converted in place only when no stored value changes: every value converts and back to
        # itself (1.50 into an integer is 2, '007' is 7). A cast pyarrow refuses is a keep.
        import pyarrow as pa
        import pyarrow.compute as pc
        from deltalake import QueryBuilder

        reader = QueryBuilder().register("f", table).execute(f"SELECT {_q(name)} FROM f WHERE {_q(name)} IS NOT NULL")
        for raw in reader:
            column = pa.record_batch(raw).column(0).cast(current)
            try:
                back = pc.cast(pc.cast(column, target, safe=True), current, safe=True)
            except (pa.ArrowInvalid, pa.ArrowNotImplementedError, pa.ArrowTypeError):
                return False
            if not pc.all(pc.equal(back, column)).as_py():
                return False
        return True

    def _rewrite(self, folder, table, plan) -> None:
        # One overwrite, in one commit, of the whole table in its new schema: delta-rs can't
        # change a column's type. The old files stay until a VACUUM.
        import pyarrow as pa
        from deltalake import QueryBuilder, write_deltalake

        schema = pa.schema([f for f, _ in plan])
        reader = QueryBuilder().register("f", table).execute("SELECT * FROM f")

        def batches():
            for raw in reader:
                batch = pa.record_batch(raw)
                arrays = [
                    pa.nulls(batch.num_rows, f.type) if src is None else batch.column(src).cast(f.type, safe=True)
                    for f, src in plan
                ]
                yield pa.RecordBatch.from_arrays(arrays, schema=schema)

        feed = _Feed(schema, batches())
        with feed.raising():
            write_deltalake(table, feed.reader, mode="overwrite", schema_mode="overwrite")

    def _stage(self, staging_table: str, columns: dict) -> None:
        import pyarrow as pa
        from deltalake import DeltaTable

        self.drop_staging_table(staging_table)
        # Held until the run lets the directory go, and released by the kernel if the process
        # dies: the precise in-use test for another worker's cleanup on this host.
        path, lock = local_staging.take(_STAGING_ROOT, staging_table)
        schema = pa.schema(
            [pa.field(c, t) for c, t in columns.items()]
            + [
                pa.field("_dr_extracted_at", pa.timestamp("us", "UTC")),
                pa.field("_dr_operation", pa.string()),
                # The columns an event did not carry; NULL when it is complete.
                pa.field("_dr_absent", pa.list_(pa.string())),
                pa.field("_dr_seq", pa.int64()),
            ]
        )
        DeltaTable.create(str(path / "rows"), schema=schema)
        self._stages[staging_table] = _Stage(path=path, columns=columns, lock=lock)

    def write_staging(self, staging_table: str, records: Iterator[Record]) -> None:
        import pyarrow as pa
        from deltalake import write_deltalake

        if self._canceled:
            raise RuntimeError("The write was canceled")
        stage = self._stages[staging_table]
        rows = list(records)
        if not rows:
            return
        arrays = {}
        for c, t in stage.columns.items():
            try:
                arrays[c] = pa.array([_value(r.data.get(c), t) for r in rows], type=t)
            except (pa.ArrowException, OverflowError, TypeError, ValueError, ArithmeticError):
                # Named by column, never by value.
                raise PipelineConfigError(
                    f"A value of column {c} doesn't fit the destination column's type, {_type_name(t)}."
                ) from None
        arrays["_dr_extracted_at"] = pa.array([r.extracted_at for r in rows], type=pa.timestamp("us", "UTC"))
        arrays["_dr_operation"] = pa.array(
            [r.operation.value if r.operation is not None else None for r in rows], type=pa.string()
        )
        arrays["_dr_absent"] = pa.array(
            [[c for c in stage.columns if c not in r.data] or None for r in rows], type=pa.list_(pa.string())
        )
        arrays["_dr_seq"] = pa.array([next(stage.seq) for _ in rows], type=pa.int64())
        write_deltalake(str(stage.path / "rows"), pa.table(arrays), mode="append")

    def _query(self, staging_table: str, sql: str, final=None):
        from deltalake import DeltaTable, QueryBuilder

        builder = QueryBuilder().register("stg", DeltaTable(str(self._stages[staging_table].path / "rows")))
        if final is not None:
            builder = builder.register("final", final)
        return builder.execute(sql)

    def _scalar(self, staging_table: str, sql: str, final=None):
        import pyarrow as pa

        rows = pa.table(self._query(staging_table, sql, final)).to_pylist()
        return next(iter(rows[0].values())) if rows else None

    def _latest(self, staging_table: str, columns, pk, where: str = "TRUE", extra: str = ""):
        # One row per key, the newest by staging order.
        keys = ", ".join(_q(c) for c in pk)
        return self._query(
            staging_table,
            f"SELECT {', '.join(_q(c) for c in columns)}, _dr_extracted_at, _dr_operation{extra} FROM "
            f"(SELECT *, ROW_NUMBER() OVER (PARTITION BY {keys} ORDER BY _dr_seq DESC) AS _dr_rn FROM stg "
            f"WHERE {where}) WHERE _dr_rn = 1",
        )

    def _refuse_null_keys(self, staging_table: str, folder: str, pk) -> None:
        # As on Postgres: a key column that joined the key after the table was made stays
        # nullable, and the merge's t.k = s.k never matches NULL, so a row with no value in it was
        # inserted again on every run (#174). A key column the table made NOT NULL refuses such a
        # row, but delta-rs's message previewed the rows (#172). Both are refused here, naming the
        # column; the stage is local, so the check costs one local scan.
        import pyarrow as pa

        rows = pa.table(
            self._query(
                staging_table,
                f"SELECT {', '.join(f'({_q(c)} IS NULL) AS {_q(c)}' for c in pk)} FROM stg "
                f"WHERE ({' OR '.join(f'{_q(c)} IS NULL' for c in pk)}) "
                f"AND (_dr_operation IS DISTINCT FROM 'TRUNCATE') LIMIT 1",
            )
        ).to_pylist()
        if rows:
            empty = [c for c in pk if rows[0][c]]
            raise PipelineConfigError(
                f"A row has no value in {', '.join(empty)}, part of the pipeline's key, so it can't be told "
                f"apart from other rows in {folder}. Fill the key at the source, or choose other key "
                f"columns, then run the pipeline again."
            )

    @staticmethod
    def _on(pk) -> str:
        return " AND ".join(f"t.{_q(c)} = s.{_q(c)}" for c in pk)

    @staticmethod
    def _differs(values: dict, revives: bool) -> str | None:
        # When a matched row is rewritten: a value staged for it differs from the table's, or
        # (`revives`) the row is marked deleted and the write brings it back. A row read again
        # unchanged is left as it is, _extracted_at included, and a merge that changes no row
        # makes no commit (measured, deltalake 1.6.6). `values` maps each quoted column to the
        # expression written to it. None when nothing could differ (a table of only its key).
        differs = [f"(t.{c} IS DISTINCT FROM {v})" for c, v in values.items()]
        if revives:
            differs.append(f"(t.{_q(_CURATED_DELETED)} IS NOT NULL)")
        return " OR ".join(differs) or None

    def _marks(self, staging_table: str, table, source: str, pk, deletes: bool, absent: bool) -> int:
        # The rows a SOFT_DELETE merge will mark deleted, counted before it: Delta's metrics
        # count a marked row as updated, and no longer every matched row is. `deletes`: a
        # source row whose last change is a delete; `absent`: a row the source no longer has.
        on = self._on(pk)
        live = f"(t.{_q(_CURATED_DELETED)} IS NULL)"
        marks = 0
        if deletes:
            marks += self._scalar(
                staging_table,
                f"SELECT COUNT(*) AS n FROM final t JOIN ({source}) s ON {on} WHERE (s._dr_operation = 'DELETE') AND {live}",
                table,
            )
        if absent:
            marks += self._scalar(
                staging_table,
                f"SELECT COUNT(*) AS n FROM final t WHERE {live} AND NOT EXISTS (SELECT 1 FROM ({source}) s WHERE {on})",
                table,
            )
        return marks

    def _lineage(self) -> list[tuple[str, str, bool]]:
        # The lineage columns this pipeline writes (#451), each with what an insert gives it (from
        # the stage's `s`) and whether an update rewrites it: `_run_id` wherever `_extracted_at` is
        # written; `_first_seen_at` once, on insert, never again. The run id is the control plane's
        # uuid, checked as one before it is put in the condition.
        out = []
        if RUN_ID in self.curated_columns:
            run = "NULL" if self.run_id is None else f"'{uuid.UUID(self.run_id)}'"
            out.append((RUN_ID, run, True))
        if FIRST_SEEN_AT in self.curated_columns:
            out.append((FIRST_SEEN_AT, "s._dr_extracted_at", False))
        return out

    def merge_to_final(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        write_mode: WriteMode,
        delete_strategy: DeleteStrategy,
        refill: list[str] | None = None,
    ) -> WriteResult:
        folder = self._folder(stream)
        stage = self._stages[staging_table]
        pk = primary_key_columns
        data_cols = list(stage.columns)
        with _writing(folder):
            self._refuse_null_keys(staging_table, folder, pk)
            table = self._table(folder)
            staged = self._scalar(staging_table, "SELECT COUNT(*) AS n FROM stg")
            # An empty snapshot is far likelier a source problem than a genuinely emptied table,
            # and these modes would remove every row: refused, as on Postgres.
            removes_rows = write_mode == WriteMode.REPLACE or delete_strategy in (
                DeleteStrategy.HARD_DELETE,
                DeleteStrategy.SOFT_DELETE,
            )
            if staged == 0:
                if removes_rows:
                    self._refuse_an_empty_snapshot(
                        staging_table,
                        table,
                        folder,
                        soft=write_mode != WriteMode.REPLACE and delete_strategy == DeleteStrategy.SOFT_DELETE,
                    )
                return WriteResult(0, 0, 0, 0, 0)

            soft = write_mode == WriteMode.MERGE and delete_strategy == DeleteStrategy.SOFT_DELETE
            marked = (
                self._marks(staging_table, table, "SELECT * FROM stg", pk, deletes=False, absent=True) if soft else 0
            )
            latest = self._latest(staging_table, data_cols, pk)
            if write_mode == WriteMode.REPLACE:
                deleted = table.count()
                inserted = self._overwrite(table, latest, data_cols)
                updated = 0
            else:
                values = {_q(c): f"s.{_q(c)}" for c in data_cols}
                values[_q(_CURATED_TS)] = "s._dr_extracted_at"
                lineage = self._lineage()
                values.update({_q(n): v for n, v, _ in lineage})
                merger = table.merge(latest, predicate=self._on(pk), source_alias="s", target_alias="t")
                if write_mode == WriteMode.MERGE:
                    keys = {_q(c) for c in pk}
                    differs = self._differs(
                        {_q(c): f"s.{_q(c)}" for c in data_cols if _q(c) not in keys},
                        revives=soft,
                    )
                    # `_first_seen_at` only on insert (#451).
                    once = {_q(n) for n, _, rewritten in lineage if not rewritten}
                    updates = {k: v for k, v in values.items() if k not in keys and k not in once}
                    if soft:
                        # A key present in this snapshot is live again.
                        updates[_q(_CURATED_DELETED)] = "NULL"
                    if differs:
                        merger = merger.when_matched_update(updates=updates, predicate=differs)
                else:
                    fill = [c for c in (refill or []) if c in data_cols and c not in pk]
                    if fill:
                        # APPEND leaves an existing row alone; a rebuilt column is filled in it
                        # too, and only where it is NULL.
                        merger = merger.when_matched_update(
                            updates={_q(c): f"COALESCE(t.{_q(c)}, s.{_q(c)})" for c in fill},
                            predicate=" OR ".join(f"(t.{_q(c)} IS NULL AND s.{_q(c)} IS NOT NULL)" for c in fill),
                        )
                merger = merger.when_not_matched_insert(updates=values)
                if delete_strategy == DeleteStrategy.HARD_DELETE:
                    merger = merger.when_not_matched_by_source_delete()
                elif delete_strategy == DeleteStrategy.SOFT_DELETE:
                    # The IS NULL guard keeps this idempotent, as on Postgres.
                    merger = merger.when_not_matched_by_source_update(
                        updates={_q(_CURATED_DELETED): "now()"}, predicate=f"t.{_q(_CURATED_DELETED)} IS NULL"
                    )
                metrics = merger.execute()
                inserted = metrics["num_target_rows_inserted"]
                updated = metrics["num_target_rows_updated"]
                deleted = metrics["num_target_rows_deleted"]
                if soft:
                    # Delta counts a row marked deleted as updated.
                    updated, deleted = updated - marked, marked
            self._clear_marks(folder, refill)
        written = inserted + updated
        return WriteResult(
            records_written=written,
            records_skipped=staged - written,
            records_inserted=inserted,
            records_updated=updated,
            records_deleted=deleted,
        )

    def _refuse_an_empty_snapshot(self, staging_table: str, table, folder: str, soft: bool) -> None:
        # As on Postgres: only live rows count under SOFT_DELETE.
        live = f" WHERE {_q(_CURATED_DELETED)} IS NULL" if soft else ""
        existing = self._scalar(staging_table, f"SELECT COUNT(*) AS n FROM final{live}", table)
        if existing:
            raise RuntimeError(
                f"The source returned no rows; refusing to remove the {existing} rows in {folder}. "
                f"If the source really is empty, clear the destination table yourself."
            )

    def _overwrite(self, table, latest, data_cols) -> int:
        # REPLACE: the table's rows become the deduped stage, in one commit; its schema, and the
        # markers in it, stay.
        import pyarrow as pa
        from deltalake import write_deltalake

        schema = pa.schema(table.schema().to_arrow())
        names = set(data_cols)

        def batches():
            for raw in latest:
                batch = pa.record_batch(raw)
                arrays = []
                for f in schema:
                    if f.name in names:
                        arrays.append(batch.column(f.name).cast(f.type))
                    elif f.name == _CURATED_TS or (f.name == FIRST_SEEN_AT and f.name in self.curated_columns):
                        arrays.append(batch.column("_dr_extracted_at").cast(f.type))
                    elif f.name == RUN_ID and f.name in self.curated_columns:
                        arrays.append(pa.array([self.run_id] * batch.num_rows, f.type))
                    else:
                        arrays.append(pa.nulls(batch.num_rows, f.type))
                yield pa.RecordBatch.from_arrays(arrays, schema=schema)

        feed = _Feed(schema, batches())
        with feed.raising():
            write_deltalake(table, feed.reader, mode="overwrite")
        return feed.rows

    def _clear_marks(self, folder: str, refill) -> None:
        # After the commit that filled the columns: a run that dies in between leaves the marker,
        # and the next run refills again, which changes nothing.
        if not refill:
            return
        table = self._table(folder)
        for c in refill:
            table.alter.set_column_metadata(c, {_MARK: ""})

    def apply_changes(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        delete_strategy: DeleteStrategy,
        full_snapshot: bool = False,
        refill: list[str] | None = None,
    ) -> WriteResult:
        import pyarrow as pa

        folder = self._folder(stream)
        stage = self._stages[staging_table]
        pk = primary_key_columns
        data_cols = list(stage.columns)
        update_cols = [c for c in data_cols if c not in pk]
        soft = delete_strategy == DeleteStrategy.SOFT_DELETE
        deleted_col = _q(_CURATED_DELETED)
        with _writing(folder):
            self._refuse_null_keys(staging_table, folder, pk)
            table = self._table(folder)
            if full_snapshot and delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
                # A change read's snapshot that found no rows: refused, as on Postgres.
                snapshot = self._scalar(
                    staging_table,
                    "SELECT COUNT(*) AS n FROM stg WHERE (_dr_operation IS NULL) "
                    "OR (_dr_operation NOT IN ('DELETE', 'TRUNCATE'))",
                )
                if snapshot == 0:
                    self._refuse_an_empty_snapshot(staging_table, table, folder, soft=soft)
            conditions = ["_dr_operation IS DISTINCT FROM 'TRUNCATE'"]
            truncated = False
            if delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
                # A source TRUNCATE empties the table at that point in the stream: only what came
                # after the last one is applied, and every other row is deleted (SOFT_DELETE:
                # marked) in the same commit.
                truncated_at = self._scalar(
                    staging_table, "SELECT MAX(_dr_seq) AS n FROM stg WHERE _dr_operation = 'TRUNCATE'"
                )
                if truncated_at is not None:
                    truncated = True
                    conditions.append(f"_dr_seq > {int(truncated_at)}")
            else:
                conditions.append("_dr_operation IS DISTINCT FROM 'DELETE'")
            # Each condition in parentheses: DataFusion reads "a IS DISTINCT FROM 'x' AND b" as
            # "a IS DISTINCT FROM ('x' AND b)" (measured).
            where = " AND ".join(f"({c})" for c in conditions)

            # A column some event left out takes the newest value an event in the batch sent for
            # that key, else the table's current value, as on Postgres.
            omitted = {
                row["c"]
                for row in pa.table(
                    self._query(
                        staging_table,
                        f"SELECT DISTINCT UNNEST(_dr_absent) AS c FROM stg WHERE {where} AND (_dr_absent IS NOT NULL) "
                        f"AND (_dr_operation IS DISTINCT FROM 'DELETE')",
                    )
                ).to_pylist()
            } & set(update_cols)
            keys = ", ".join(_q(c) for c in pk)
            columns, extra = [], ""
            for i, c in enumerate(data_cols):
                if c not in omitted:
                    columns.append(_q(c))
                    continue
                sent = f"NOT COALESCE(array_has(_dr_absent, '{c.replace(chr(39), chr(39) * 2)}'), FALSE)"
                columns.append(
                    f"FIRST_VALUE({_q(c)}) OVER (PARTITION BY {keys} ORDER BY {sent} DESC, _dr_seq DESC) AS {_q(c)}"
                )
                extra += f", BOOL_OR({sent}) OVER (PARTITION BY {keys}) AS _dr_sent_{i}"
            ordered = ", ".join(columns)
            newest = (
                f"SELECT * FROM (SELECT {ordered}, _dr_extracted_at, _dr_operation{extra}, "
                f"ROW_NUMBER() OVER (PARTITION BY {keys} ORDER BY _dr_seq DESC) AS _dr_rn FROM stg WHERE {where}) "
                f"WHERE _dr_rn = 1"
            )
            staged = self._scalar(staging_table, "SELECT COUNT(*) AS n FROM stg")
            # The rows a delete event will remove or mark, counted before the merge: its metrics
            # don't tell them from the rows a TRUNCATE or a snapshot's absent keys remove.
            removed = 0
            if soft:
                removed = self._marks(staging_table, table, newest, pk, deletes=True, absent=False)
            elif delete_strategy == DeleteStrategy.HARD_DELETE and not truncated:
                # After a TRUNCATE every row the table had is the truncate's to remove, as on
                # Postgres and SQL Server, which empty the table before a later delete looks.
                removed = self._scalar(
                    staging_table,
                    f"SELECT COUNT(*) AS n FROM final t JOIN ({newest}) s ON {self._on(pk)} "
                    f"WHERE (s._dr_operation = 'DELETE')",
                    table,
                )
            marked = removed + (
                self._marks(staging_table, table, newest, pk, deletes=False, absent=True)
                if soft and (truncated or full_snapshot)
                else 0
            )
            latest = self._query(staging_table, newest)
            sets = {}
            for i, c in enumerate(data_cols):
                if c in pk:
                    continue
                sets[_q(c)] = (
                    f"CASE WHEN s._dr_sent_{i} THEN s.{_q(c)} ELSE t.{_q(c)} END" if c in omitted else f"s.{_q(c)}"
                )
            sets[_q(_CURATED_TS)] = "s._dr_extracted_at"
            inserts = {_q(c): f"s.{_q(c)}" for c in data_cols}
            inserts[_q(_CURATED_TS)] = "s._dr_extracted_at"
            lineage = self._lineage()
            inserts.update({_q(n): v for n, v, _ in lineage})
            merger = table.merge(latest, predicate=self._on(pk), source_alias="s", target_alias="t")
            if delete_strategy == DeleteStrategy.HARD_DELETE:
                merger = merger.when_matched_delete(predicate="s._dr_operation = 'DELETE'")
            elif soft:
                # A key's last change a DELETE marks its row, once; a key the table doesn't have is
                # left alone, as on Postgres. A key inserted or updated after its delete is live again.
                merger = merger.when_matched_update(
                    updates={deleted_col: "now()"},
                    predicate=f"(s._dr_operation = 'DELETE') AND (t.{deleted_col} IS NULL)",
                )
                sets[deleted_col] = "NULL"
            # A change that leaves the row as the table has it (a replayed batch, an update to a
            # column not copied) writes nothing.
            differs = self._differs(
                {c: v for c, v in sets.items() if c not in (_q(_CURATED_TS), deleted_col)},
                revives=soft,
            )
            sets.update({_q(n): v for n, v, rewritten in lineage if rewritten})
            if differs:
                merger = merger.when_matched_update(
                    updates=sets,
                    predicate=f"(s._dr_operation IS DISTINCT FROM 'DELETE') AND ({differs})" if soft else differs,
                )
            merger = merger.when_not_matched_insert(
                updates=inserts, predicate="s._dr_operation IS DISTINCT FROM 'DELETE'"
            )
            if delete_strategy == DeleteStrategy.HARD_DELETE and (truncated or full_snapshot):
                merger = merger.when_not_matched_by_source_delete()
            elif soft and (truncated or full_snapshot):
                merger = merger.when_not_matched_by_source_update(
                    updates={deleted_col: "now()"}, predicate=f"t.{deleted_col} IS NULL"
                )
            metrics = merger.execute()
            # Only a snapshot has every row, so only a snapshot fills a rebuilt column.
            if full_snapshot:
                self._clear_marks(folder, refill)
        inserted, updated = metrics["num_target_rows_inserted"], metrics["num_target_rows_updated"]
        deleted = metrics["num_target_rows_deleted"]
        if soft:
            # Delta counts a row marked deleted as updated.
            updated, deleted = updated - marked, marked
        # What a change batch skipped: the events it staged that wrote nothing, as merge_to_final
        # counts them (staged - written). An unchanged row, a delete of a row the table doesn't have
        # or under IGNORE, an event a later one for its key replaced, an event before a TRUNCATE,
        # the TRUNCATE itself. Rows a delete event removed are taken off, never the rows a TRUNCATE
        # or a snapshot's absent keys removed: one event removes many of those (#245).
        return WriteResult(
            records_written=inserted + updated,
            records_skipped=max(0, staged - inserted - updated - removed),
            records_inserted=inserted,
            records_updated=updated,
            records_deleted=deleted,
        )

    def cleanup_stale_staging_tables(self, active_pipeline_ids: list[str]) -> int:
        # Another run's staging left on this host by a crash (local_staging.remove_stale).
        return local_staging.remove_stale(_STAGING_ROOT, active_pipeline_ids, {s.path for s in self._stages.values()})

    def drop_staging_table(self, staging_table: str) -> None:
        stage = self._stages.pop(staging_table, None)
        if stage is None:
            return
        local_staging.release(stage.path, stage.lock)

    def drop_final_table(self, stream: str) -> None:
        # Every blob under the table's folder, only when it is a Delta table.
        folder = self._folder(stream)
        container = self._require_container()
        if not self._service.has_blobs(container, f"{folder}/{_DELTA_LOG}"):
            return
        blobs, _ = self._service.blobs(container, f"{folder}/")
        for blob in blobs:
            self._service.delete(container, blob.name)

    def cancel(self) -> None:
        # Seen between staged batches; a merge or rewrite under way can't be interrupted.
        self._canceled = True

    def close(self) -> None:
        for staging_table in list(self._stages):
            self.drop_staging_table(staging_table)
        self._service = cast(_BlobService, None)
