import math
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from ferryman.enums import DataLossKind, DeleteStrategy, DiscoveryMode, TypeChangePolicy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.parameters import Value
from ferryman.records import Batch, Record

if TYPE_CHECKING:
    from ferryman import cloud


class JsonText(str):
    # A json/jsonb value as JSON text, exactly as the source rendered it. Destinations write
    # it verbatim: decoding it to Python turns numbers into floats, and re-encoding a str
    # nests the document inside a JSON string.
    pass


class ServerText(str):
    # A value Python's type can't hold (an infinite or BC date/timestamp, an interval with
    # months), carried as the source's own text. Destinations write it verbatim, and it never
    # becomes an incremental watermark: "infinity" would compare past every later value.
    pass


def can_be_a_watermark(value) -> bool:
    # Not a value past every later one (an infinity, as text or as a number) nor one no number
    # compares with (NaN): the rows that hold one are read again each run instead.
    if isinstance(value, ServerText):
        return False
    if isinstance(value, Decimal):
        # Never math.isfinite, which reads it as a float: a numeric past a float's range is finite.
        return value.is_finite()
    return not isinstance(value, float) or math.isfinite(value)


class ExactDatetime(datetime):
    # A timestamp with more fractional digits than Python keeps (SQL Server's datetime2(7) and
    # datetimeoffset(7)): the value itself cut to microseconds, never rounded, so it compares, sorts
    # and becomes a watermark as before, and `text`, the whole value in ISO 8601 form. Only a
    # destination whose column keeps every digit writes `text` (exact_text); the rest write the
    # value, cut as it always was, so a key already written with six digits stays the same key.
    text: str


class ExactTime(time):
    # The same for a time of day (SQL Server's time(7)).
    text: str


# Ferryman's own columns in a final table. `_extracted_at` is in every one; the others only where
# the pipeline writes them: `_deleted_at` under SOFT_DELETE (#450), and the lineage columns it chose
# (#451), `_run_id` (the run that last wrote the row) and `_first_seen_at` (when it first arrived).
EXTRACTED_AT = "_extracted_at"
DELETED_AT = "_deleted_at"
RUN_ID = "_run_id"
FIRST_SEEN_AT = "_first_seen_at"
# A pipeline's lineage_columns, each to the column it writes.
LINEAGE_COLUMNS = {"run_id": RUN_ID, "first_seen_at": FIRST_SEEN_AT}
# Every column Ferryman may write beside the source's.
CURATED = (EXTRACTED_AT, DELETED_AT, RUN_ID, FIRST_SEEN_AT)
# Those never a source's, whatever the pipeline writes: a source column of either name is refused,
# and their NOT NULL is Ferryman's own. A lineage name can be a source column's while unchosen.
ALWAYS_CURATED = (EXTRACTED_AT, DELETED_AT)


def refuse_lineage_type(place: str, column: str, has: str, wants: str) -> None:
    # A lineage column the pipeline writes (#451) that the table already has as another type: a
    # source's own column of that name, copied while the lineage column was off (#455). Writing
    # run ids or times into it would fail on the database's own error or mix two kinds of value,
    # and it is the user's column, never altered or dropped here.
    if has != wants:
        raise PipelineConfigError(
            f"{place} already has a column named {column} of type {has}, which isn't the lineage column Ferryman "
            f"writes ({wants}): rename or drop that column, or turn the lineage column off"
        )


_FRACTION = re.compile(r"\.(\d+)")


def exact_text(value: datetime | time, digits: int) -> str:
    # The value as ISO 8601 text with at most `digits` fractional digits, cut, never rounded: every
    # digit it has (`text`) when the column keeps them, fewer for a column that keeps fewer, which
    # would otherwise round them into another value (.9999995 into the next second).
    text = getattr(value, "text", None) or value.isoformat()
    m = _FRACTION.search(text)
    if m is None:
        return text
    kept = m.group(1)[:digits]
    return text[: m.start()] + (f".{kept}" if kept else "") + text[m.end() :]


def inside_json(value: Any) -> str:
    # A value JSON has no form for, inside a list or a document a destination holds as text
    # (json.dumps's `default`): bytes as 0x and their hex, as SQL Server and Delta write bytes
    # alone, where str() gave a memoryview's address in memory, another text on every run.
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "0x" + bytes(value).hex()
    return str(value)


def kept_name(
    column: str,
    taken: Collection[str],
    cut: Callable[[str, str], str] = lambda column, tail: column,
    *,
    day: date | None = None,
    upper: bool = False,
) -> str:
    # The name a rebuilt column's old values are kept under: "<column>_before_<yyyymmdd>" by
    # the UTC day, numbered if a rebuild that day already took the name. `cut` shortens the
    # column to leave room for the tail, by its destination's own limit.
    suffix = f"_before_{(day or datetime.now(timezone.utc).date()).strftime('%Y%m%d')}"
    if upper:
        suffix = suffix.upper()
    n = 0
    while True:
        n += 1
        tail = suffix if n == 1 else f"{suffix}_{n}"
        name = cut(column, tail) + tail
        if name not in taken:
            return name


# A staging table's name begins with this (staging_table_name), in every destination.
STAGING_PREFIX = "_dr_staging_"

# A rebuild's markers, kept with the table (a column's comment, an extended property, a field's
# metadata), so the change and what is still owed for it commit together. A column marked
# refilling is NULL in the rows that existed before its type changed, until a run that read the
# source in full fills it; a kept column holds those rows' old values, under a name the source
# never had.
# The product's old name: these values are stored on users' tables, so renaming them would hide
# a rebuild in progress.
REFILLING = "DataRoute: refilling"
KEPT = "DataRoute: kept"
REFILLING_MARK = f"{REFILLING} from the source after its type changed; cleared by the next run that fills it."


def kept_mark_of(name: str) -> str:
    # How the mark on the column kept for `name` begins, whatever the two types were.
    return f"{KEPT}: the values of {name} before its type changed from "


def kept_mark(name: str, current: str, target: str) -> str:
    return f"{kept_mark_of(name)}{current} to {target}."


def refuse_rebuild(column: str, current: str, target: str, type_change: TypeChangePolicy, in_key: bool) -> None:
    # The two type changes no destination rebuilds a column for: one its pipeline didn't ask to
    # have rebuilt, and one to a column of the key. `column` is the column with its place.
    if type_change != TypeChangePolicy.REBUILD:
        raise PipelineConfigError(
            f"Incompatible type change for {column}: {current} -> {target} "
            f"(not a safe widening). Change the destination column yourself, or set the "
            f"pipeline to rebuild the column when its type changes."
        )
    if in_key:
        raise PipelineConfigError(
            f"Incompatible type change for {column}: {current} -> {target}. "
            f"It is part of the primary key, which a rebuild never changes: change the "
            f"destination column yourself."
        )


def removes_rows(write_mode: WriteMode, delete_strategy: DeleteStrategy) -> bool:
    # Whether a snapshot written this way removes (or marks) the table's rows it doesn't hold:
    # an empty one would take every row.
    return write_mode == WriteMode.REPLACE or delete_strategy in (
        DeleteStrategy.HARD_DELETE,
        DeleteStrategy.SOFT_DELETE,
    )


def marks_rows(write_mode: WriteMode, delete_strategy: DeleteStrategy) -> bool:
    # Whether it marks them rather than removes them, so only live rows count as there to lose.
    return write_mode != WriteMode.REPLACE and delete_strategy == DeleteStrategy.SOFT_DELETE


def refuse_empty_snapshot(existing: int, place: str) -> None:
    # An empty snapshot is far likelier a source problem (a revoked grant, an RLS policy, a
    # transiently empty view) than a genuinely emptied table, and removing (or marking) every
    # row on it is refused before anything is touched; a user whose source really is empty
    # clears the destination table themselves. `existing`: the rows it would take.
    if existing:
        raise RuntimeError(
            f"The source returned no rows; refusing to remove the {existing} rows "
            f"in {place}. If the source really is empty, clear the destination table yourself."
        )


def data_loss(column: str, kind: DataLossKind, source_type: str, target_type: str, key: bool) -> dict:
    # One column a destination holds less of than the source has: the pipeline's record of it, in
    # the shape the API returns and an acknowledgement names (#264).
    return {"column": column, "kind": kind.value, "from": source_type, "to": target_type, "key": key}


@dataclass
class SourceSchema:
    stream: str
    columns: dict[str, str]  # column_name -> full DDL type (format_type)
    not_null: set[str] = field(default_factory=set)  # columns the source marks NOT NULL
    # The source's own PRIMARY KEY, in key order; empty when it has none or can't say (a view).
    primary_key: list[str] = field(default_factory=list)
    # The only columns an INCREMENTAL read can follow, when the source can follow just some (a
    # folder of files, by when each file changed); None means any column, and empty none: the
    # stream can't be read incrementally (a Delta table with no column
    # that orders).
    cursor_columns: list[str] | None = None
    # The read settings this schema was read with (base.read_schema), defaults and anything the
    # source worked out filled in; None for a source that takes none.
    read_options: dict | None = None
    # The columns came from part of the stream (DiscoveryMode.SAMPLE): a run may find more.
    sampled: bool = False
    # False when this stream can't be read by CDC though its source can (a folder of files that
    # isn't a Delta table, which has no change feed), so the wizard doesn't offer it (#108).
    cdc: bool = True


@dataclass
class StreamLevel:
    # One level of a source whose streams are folders (BaseSource.browsable_streams): the folders
    # directly under a path, by their whole paths; `table` when the path is itself a table (a
    # Delta table), whose folders are then not offered; `whole` when the path is the top and
    # everything under it can be read as one stream; `cut` when there were more folders than
    # were listed.
    folders: list[str]
    table: bool = False
    whole: str | None = None
    cut: bool = False


@dataclass
class SchemaChanges:
    # What preparing the destination changed in its table, each as {"column", "change", "from",
    # "to"}: change is added, widened, converted (in place, values kept), kept_as (the old column
    # renamed to "to", its values kept there), not_null_set, not_null_dropped, or key_replaced (the
    # table's primary key, "from", dropped for a unique key on the pipeline's, "to"). The executor adds
    # no_longer_in_source for a column that has just left the source.
    changes: list[dict] = field(default_factory=list)
    # Columns that a rebuild added and whose existing rows are still NULL: this run must read the
    # source in full, and the merge fills them where NULL. The destination keeps this with the
    # table (a marker on the column), so a run that dies after the change still refills.
    refill: list[str] = field(default_factory=list)
    # The table's columns the source no longer has, the destination's own aside.
    not_in_source: list[str] = field(default_factory=list)
    # Ferryman's own columns (CURATED) the table has and this pipeline doesn't write: kept, never
    # dropped, by their names in the table.
    not_written: list[str] = field(default_factory=list)
    # Columns the table holds less of than the source has, found only against the table as it is
    # (a key column kept narrower than the source's type, since it can't be altered): data_loss
    # entries, added to the destination's lossy_columns by the executor.
    data_loss: list[dict] = field(default_factory=list)


@dataclass
class WriteResult:
    records_written: int
    records_skipped: int
    # None when a destination can't tell them apart; records_written stays inserted + updated.
    records_inserted: int | None = None
    records_updated: int | None = None
    records_deleted: int | None = None


def merged(staged: int, inserted: int, updated: int, deleted: int) -> WriteResult:
    # What a snapshot's merge wrote: skipped is what it staged less what it wrote.
    written = inserted + updated
    return WriteResult(
        records_written=written,
        records_skipped=staged - written,
        records_inserted=inserted,
        records_updated=updated,
        records_deleted=deleted,
    )


def changes_applied(staged: int, inserted: int, updated: int, removed: int, deleted: int) -> WriteResult:
    # What a change batch skipped: the events it staged that wrote nothing, as a merge counts
    # them (staged - written). An unchanged row, a delete of a row the table doesn't have or
    # under IGNORE, an event a later one for its key replaced, an event before a TRUNCATE, the
    # TRUNCATE itself. Rows a delete event removed (`removed`, of `deleted`) are taken off, never
    # the rows a TRUNCATE or a snapshot's absent keys removed: one event removes many of those
    # (#245).
    return WriteResult(
        records_written=inserted + updated,
        records_skipped=max(0, staged - inserted - updated - removed),
        records_inserted=inserted,
        records_updated=updated,
        records_deleted=deleted,
    )


@dataclass
class CatalogColumn:
    name: str
    type: str
    nullable: bool


@dataclass
class TableDescription:
    # One destination table as it is now: columns in table order, its key's columns (the primary
    # key's, or without one those of the unique index Ferryman dedups on), and the database's
    # estimates of its rows and size, None when it has none.
    columns: list[CatalogColumn]
    key: list[str]
    rows: int | None = None
    bytes: int | None = None


@dataclass(frozen=True)
class AccessCheck:
    # One thing a connection's credentials were asked about (#288), in the words its form shows
    # ("May read the tables in schema src"), and how it came out:
    # - passed;
    # - failed, with why in `detail` and, where a statement grants it, that statement in `fix`;
    # - not_checked, with why in `detail`: the database can't be asked without changing it, or
    #   there is no place named to ask about;
    # - warning, with what in `detail` and its statement in `fix`: a right only some pipelines
    #   need is missing. The connection can't know what its pipelines will do, so it never
    #   stops a save; the app waits for the person.
    check: str
    outcome: str
    detail: str | None = None
    fix: str | None = None


PASSED, FAILED, NOT_CHECKED, WARNING = "passed", "failed", "not_checked", "warning"


@dataclass(frozen=True)
class ChangeRead:
    # What a change read (CDC, CHANGE_TRACKING) is given: where the last run's changes ended, or
    # no position at all, which is a new snapshot and then the changes after it.
    # The replication slot's name, and the pipeline's id for a source that keeps none.
    slot: str = ""
    # The last run's checkpoint, whole, for a source whose position isn't an LSN (a Delta table's
    # version, a binary log's file and position), and its LSN for one whose is.
    checkpoint: dict | None = None
    lsn: str | None = None
    table: str | None = None
    # The pipeline's key: what a key-changing update deletes the old row by.
    key_columns: list[str] | None = None
    # The source may end the read early by a rule of its own (reads_in_parts): never a refill's.
    parts: bool = False


@dataclass(frozen=True)
class IncrementalRead:
    # What an INCREMENTAL read is given: the column it follows and the watermark it reads from
    # (None: from the start), at it too (>=) when inclusive.
    cursor_column: str
    cursor_value: Any = None
    inclusive: bool = False
    # A capped read (Pipeline.max_rows_per_run): at most this many rows in (cursor, key) order,
    # the key the pipeline's, strictly after `resume`, where the last one stopped.
    row_limit: int | None = None
    key_columns: list[str] | None = None
    resume: dict | None = None
    # The read stops inside a tie at the watermark it was given, so it reads at it again.
    partial_watermark: bool = False
    # The source may end the read early by a rule of its own (reads_in_parts), and whether a row
    # read again then replaces the one written (false under APPEND).
    parts: bool = False
    rewrites: bool = False
    # The last run's discovery_checkpoint(), kept only with the watermark it was measured with.
    discovery: dict | None = None


# How extract() is to read: one of the two above, or None for a full read.
Read = ChangeRead | IncrementalRead


class BaseSource(ABC):
    name: str
    # The product name people pick a connector by ("PostgreSQL"); `name` is the stable key
    # stored on a connection. Empty falls back to the key in the catalog.
    display_name: str = ""
    supported_strategies: list
    config_schema: dict
    # What the source database must provide before its change read (CDC, or SQL Server's
    # CHANGE_TRACKING; a source has one) can work, shown when it is picked.
    # cdc_prerequisite_problems() checks them against the live source at pre-flight.
    cdc_prerequisites: list[str] = []
    # Whether its change read carries deletes. False (Cosmos DB's change feed, latest version
    # mode): a document deleted at the source is never heard of, so a pipeline reading its changes
    # takes only the delete strategy IGNORE (validation.validate_capabilities).
    change_read_deletes: bool = True
    # The level above a stream that a connection may leave unset (a schema, a database): the
    # config key it lives under, the wizard's word for it, and what leaving it unset means.
    # None means the source has no such level and the wizard lists its streams directly.
    namespace_key: str | None = None
    namespace_label: str = ""
    default_namespace: str | None = None
    # What joins a namespace to a stream when one is shown: sales.orders, or a container and its
    # folder, lake/sales/orders.
    namespace_separator: str = "."
    # The settings that say which database a connection reaches, host first, each with the default
    # it takes when unset, so two connections to one database are known as one
    # (validation.database_of). Empty: a connection is only ever the same as itself.
    database_settings: dict = {}
    # Whether the database takes two names differing only in case for one namespace or table
    # (SQL Server under its default collation): places are then compared with case folded
    # (api/places.same_place), and the catalog says so to the wizard.
    names_ignore_case: bool = False
    # The database a cloud credential signs in to through this connector (cloud.DATABASES); None
    # when it can only sign in with its own password. The settings a credential's sign-in takes
    # the place of: left out with a credential, and those that aren't secrets required without.
    cloud_database: str | None = None
    cloud_replaces: tuple[str, ...] = ("password",)
    # What the database and the connection need for each cloud's sign-in, shown on the form.
    cloud_needs: dict[str, str] = {}
    # The token to sign in with instead, set by secrets.resolve_connection on this instance just
    # before connect(), so it never sits in a config. None signs in with the config's password.
    cloud_token: str | None = None
    # Makes a fresh token from the same credential, set alongside cloud_token, for a connector
    # whose every request signs in (Blob Storage) and whose read can outlast one token.
    renew_cloud_token: Callable[[], str] | None = None
    # For a connector whose every request is signed rather than sent a token (S3): the keys, and
    # what makes fresh ones, set in place of the two above.
    cloud_keys: "cloud.AwsKeys | None" = None
    renew_cloud_keys: "Callable[[], cloud.AwsKeys] | None" = None
    # JSON Schema of the settings a pipeline gives this source on how to read its stream (a
    # folder's file format), stored as read_config.options and fixed once the pipeline exists,
    # except a property marked x-editable, which doesn't decide the columns. Empty: none.
    read_schema: dict = {}
    # The columns this run copies (#210), set by the executor before extract(), since only
    # discover() says which the source still has: the pipeline's chosen ones among them, or None
    # for every column. A source may read only these; the executor drops any other a record carries.
    copied_columns: list[str] | None = None

    def __init__(
        self,
        *,
        read_options: dict | None = None,
        discovery_mode: DiscoveryMode = DiscoveryMode.RUN,
        discovery_position: dict | None = None,
    ) -> None:
        # What a pipeline gives the source it reads with, each known before the source is made
        # (registry.get_source, validation.make_source), never set on it afterwards.
        # read_options: its read settings, checked (validation.checked_read_options). Empty when it gives none.
        self.read_options: dict = dict(read_options or {})
        # How discover() may find the columns (DiscoveryMode); a run's is RUN.
        self.discovery_mode = discovery_mode
        # The last run's discovery_checkpoint(); None for a first run or after a restart. The one
        # setting the executor takes back, for a refill, which it learns of only once the
        # destination has prepared its table.
        self.discovery_position = discovery_position

    @abstractmethod
    def connect(self, config: dict) -> None: ...

    @abstractmethod
    def discover(self, stream: str) -> SourceSchema: ...

    @abstractmethod
    def extract(self, stream: str, state: Read | None) -> Iterator[Record]: ...

    # Whose text a read's batches hold (extract_batches), for a source that can hand a read over
    # as batches: "postgres" for values as a PostgreSQL server writes them (a folder's Parquet
    # files write theirs so too, FolderSource), "sqlserver" for the text a SQL Server makes of
    # each (AzureSqlSource._as_text), "mysql" for a MySQL or MariaDB server's (MySqlSource). None:
    # it reads only by records. A run goes by batches only when its destination reads that text
    # (BaseDestination.reads_text) and nothing has to look at a value on the way: a change read
    # with a place, a capped read and one with an unverified key stay extract()'s.
    batch_text: str | None = None
    # Whether a read that may end early by the source's own rule (reads_in_parts) goes by batches
    # all the same: only where that end falls between batches as it falls between records.
    parts_by_batches: bool = False
    # Whether a change read with no place to read changes from, which reads every row, hands
    # those rows over by batches (extract_snapshot).
    snapshot_by_batches: bool = False

    def extract_batches(
        self, stream: str, columns: list[str], read: IncrementalRead | None = None
    ) -> Iterator[Batch | list[Record]]:
        # The rows extract() would give for a full read (None) or this incremental one, these
        # columns only and in this order, as batches (records.Batch). Rows the source has no text
        # for (a file among a folder's whose values are another type's) it hands over among them
        # as the records extract() makes of them, in the read's order: never a text made of a
        # record, nor a record of a text.
        raise NotImplementedError

    def extract_snapshot(self, stream: str, columns: list[str], read: ChangeRead) -> Iterator[Batch | list[Record]]:
        # What extract() would give for this change read, which has no place and so reads every
        # row: the rows as batches, as extract_batches hands a full read over, then the changes
        # the source reads after them, if any, as the records extract() makes of them. It leaves
        # checkpoint() and extracted_full_snapshot() as extract() would.
        raise NotImplementedError

    def hands_over(self, stream: str, columns: list[str]) -> bool:
        # Whether these columns of the stream can all go as batches: not so for a source with a
        # column whose text it has no form for, which keeps the read on records.
        return True

    def highest_cursor(self) -> Any:
        # After an incremental extract_batches: the highest value of its cursor column among the
        # rows handed over, as a record would carry it, never one that can't be a watermark (a
        # ServerText); None when there is none.
        return None

    def carried_as_text(self, stream: str, columns: list[str]) -> set[str]:
        # Which of these columns a record carries as the very text a batch holds. Such a column
        # lands the same either way in a destination that holds it as plain text.
        return set()

    def checkpoint(self) -> dict | None:
        return None

    def extracted_full_snapshot(self) -> bool:
        # True when the last extract() yielded every row of the stream (a CDC bootstrap or
        # re-bootstrap), so the destination may treat keys absent from it as deleted.
        return False

    def source_stats(self) -> dict | None:
        # What the source said of the stream's size as this run read it, kept on the run
        # (pipeline_runs.source_stats) and shown with it: only what came with a request the
        # read makes anyway, never a count or a query of its own. Estimates, the source's
        # own, and never a row's value. None: the source says nothing.
        return None

    @classmethod
    def row_cap_problem(cls, read_options: dict) -> str | None:
        # Why an INCREMENTAL read of this source can't be capped (a pipeline's
        # max_rows_per_run), or None. A source that can takes, in its IncrementalRead, row_limit,
        # key_columns (the pipeline's key) and, carrying on, resume: it reads in (cursor,
        # key) order, NULL cursors where its index puts them, from strictly after resume, and
        # stops at the limit.
        return f"{cls.display_name or cls.name} can't stop a read at a number of rows"

    def resume_position(self) -> dict | None:
        # Where the last capped extract() stopped ({"cursor": value, "key": [values]}, raw: the
        # executor serializes them as it does a watermark), or None when it read to the end.
        # After a change read that ended early by the source's own rule, it says only whether the
        # read began where a part before it stopped ({"carried_on": bool}): the place itself is in
        # the source's checkpoint(), which carries "resume" too.
        return None

    # A source that may end an INCREMENTAL or change read before its end by a rule of its own (a
    # folder's files_per_run, a file whose columns the run doesn't have yet, a container's
    # documents_per_run). Its read then has parts
    # set, with key_columns and resume as a capped read's, whatever the pipeline's row cap, and
    # it says where it stopped (resume_position). A read without parts (a refill) must reach
    # the end.
    reads_in_parts = False

    @classmethod
    def part_problem(cls, read_strategy, read_options: dict) -> str | None:
        # Why a read setting that ends a read early (above) can't be used with this read
        # strategy or these settings, or None.
        return None

    def discovery_checkpoint(self) -> dict | None:
        # How an INCREMENTAL source found what changed, for its next run (a Blob Storage folder's
        # place in the change feed), stored in the checkpoint beside the watermark as
        # "discovery", JSON as it is. None: the source has none.
        return None

    def list_namespaces(self) -> list[str]:
        # The values the namespace can take, for the UI selector. Default empty.
        return []

    def list_streams(self) -> list[str]:
        # Enumerate the tables/views the source can read (for the UI table picker).
        # Default empty — callers fall back to manual stream entry.
        return []

    # Whether the streams are folders found a level at a time (list_stream_level), for a source
    # that can hold more of them than a list can show: the wizard then asks for one level when
    # its picker opens, never for list_streams.
    browsable_streams: bool = False

    def list_stream_level(self, under: str, search: str = "") -> StreamLevel:
        # The folders directly under `under` ("" for the top) whose names start with `search`.
        raise PipelineConfigError(f"{self.display_name or self.name} lists its streams whole")

    # Whether its tables declare their keys (a relational database): a pipeline key it can't
    # prove unique is then one somebody must accept (validation.validate_source_primary_key,
    # #580), and a run on such a key fails on two rows with one key. False for a source whose
    # rows have no declared key to hold a choice against (a folder of files).
    declares_keys: bool = False

    def unique_keys(self, stream: str) -> list[list[str]] | None:
        # The stream's unique keys as the source declares them, each its columns in key order,
        # the primary key first: whole-column ones a duplicate can't get past (never a partial,
        # expression, disabled or invalid index). None: not a table (a view), so nothing can be
        # proved of it, or the source can't say (default).
        return None

    def has_unique_key(self, stream: str, columns: list[str]) -> bool | None:
        # True: a declared unique key proves `columns` is unique at the source: one on a subset
        # of them does. False: definitely no covering unique key. None: can't determine.
        keys = self.unique_keys(stream)
        if keys is None:
            return None
        return any(set(key) <= set(columns) for key in keys)

    def replica_identity_columns(self, stream: str) -> set[str] | None:
        # The columns a CDC DELETE event identifies its row by. None: can't determine, or
        # the source has no CDC (default).
        return None

    def access_checks(self) -> list[AccessCheck]:
        # What these credentials may do as a source, on a connected instance (#288). By rule it only
        # asks: the catalog and the database's own privilege functions, never a statement that
        # changes anything, as cdc_prerequisite_problems never does. Default: nothing beyond
        # connecting, which is then the whole check.
        return []

    def cdc_prerequisite_problems(self, stream: str) -> list[str]:
        # What the source server, or the stream itself (a Delta table's settings), lacks for
        # its change read, as messages for the user. Checked before every such run and in
        # pre-flight, so a missing setting is a configuration error, not a run that fails and is
        # retried.
        # Default: nothing to check.
        return []

    @classmethod
    def discovery_summary(cls, discovery: dict) -> dict:
        # What a run's checkpoint shows of its discovery_checkpoint() through the API: all of it,
        # unless the source keeps more there than a person reads.
        return discovery

    @classmethod
    def stream_place(cls, stream: str) -> str:
        # The table a stream names, as a read finds it: what effective_source compares. Default:
        # the stream itself.
        return stream

    def drop_slots(self, pipeline_id_hexes: list[str]) -> dict[str, str]:
        # Drop these pipelines' CDC replication slots where nothing reads them, so they stop
        # retaining WAL. Only the slots named, never others: another deployment may read the same
        # database. Returns the ones still there, by pipeline id hex, with why: a caller that
        # dropped a slot of its own says so. Default: nothing (most sources have no slots).
        return {}

    def cancel(self) -> None:  # noqa: B027 (optional: the default does nothing)
        # Called from another thread when the run is past its time limit or no longer this
        # worker's (canceled, reclaimed), to abort the call
        # the run's thread is blocked in (it then raises there). Must be safe to call
        # concurrently with that call, and while nothing is running. Default: nothing to stop.
        pass

    @abstractmethod
    def close(self) -> None: ...


class BaseDestination(ABC):
    name: str
    # As on BaseSource.
    display_name: str = ""
    supported_write_modes: list
    supported_delete_strategies: list
    config_schema: dict
    # The level above a stream (a schema, a database), as on BaseSource, and whether the wizard
    # may create one that is missing. None means the destination has no such level.
    namespace_key: str | None = None
    namespace_label: str = ""
    default_namespace: str | None = None
    namespace_creatable: bool = False
    namespace_separator: str = "."
    # As on BaseSource.
    database_settings: dict = {}
    names_ignore_case: bool = False
    cloud_database: str | None = None
    cloud_replaces: tuple[str, ...] = ("password",)
    cloud_needs: dict[str, str] = {}
    cloud_token: str | None = None
    renew_cloud_token: Callable[[], str] | None = None
    # JSON Schema of the settings a pipeline gives this destination (where it writes): a
    # `namespace` and a `table` today. A property's `x-default-from` ("source.namespace",
    # "source.stream") says what the wizard prefills it with.
    target_schema: dict = {}
    # The longest a namespace or table name may be, in UTF-8 bytes, or None when it has no
    # limit worth checking. Postgres keeps 63 and silently cuts the rest.
    max_name_bytes: int | None = None
    # The same in characters, for a database that counts them (SQL Server: 128) and refuses a
    # longer name rather than cutting it.
    max_name_chars: int | None = None

    def __init__(
        self,
        *,
        target_options: dict | None = None,
        curated_columns: frozenset[str] = frozenset(),
        run_id: str | None = None,
    ) -> None:
        # What a pipeline gives the destination it writes with, each known before the destination
        # is made (registry.get_destination, validation.make_destination), never set afterwards.
        # target_options: its target settings beyond its namespace and table (Snowflake's `names`),
        # checked, defaults filled in (validation.checked_target_options). Empty when the
        # destination declares none.
        self.target_options: dict = dict(target_options or {})
        # Which of Ferryman's own columns beyond `_extracted_at` this pipeline writes (`DELETED_AT`,
        # `RUN_ID`, `FIRST_SEEN_AT`), by their lower-case names (validation.curated_columns), and
        # the run writing them, for `_run_id`. A table that already has one it doesn't write keeps
        # it, and its values; nothing writes to it.
        self.curated_columns = frozenset(curated_columns)
        self.run_id = run_id

    def reserved_columns(self) -> tuple[str, ...]:
        # The curated names a source column may not have: `_extracted_at` and `_deleted_at` always
        # (a pipeline can switch to SOFT_DELETE later), a lineage column only while the pipeline
        # writes it (#451). By their lower-case names; a destination that renames maps them.
        return ALWAYS_CURATED + tuple(c for c in (RUN_ID, FIRST_SEEN_AT) if c in self.curated_columns)

    def curated_name(self, name: str) -> str:
        # The name one of Ferryman's own columns has in the table (Snowflake's upper case keeps
        # the underscore: `_RUN_ID`).
        return name

    def not_written(self, table_columns, source_columns) -> list[str]:
        # Ferryman's own columns the table has that this pipeline doesn't write, by the names the
        # table has them under; `source_columns` by theirs there too, since a source column of
        # that name is the source's.
        return [
            self.curated_name(c)
            for c in CURATED[1:]
            if c not in self.curated_columns
            and self.curated_name(c) in table_columns
            and self.curated_name(c) not in source_columns
        ]

    @classmethod
    def default_table(cls, stream: str, target_options: dict) -> str:
        # The table a pipeline writes when it names none: the stream's name, unless the
        # destination's own convention says otherwise (Snowflake's upper snake case).
        return stream

    def column_name(self, name: str) -> str:
        # The name a source column has in the destination's table, under target_options.
        return name

    def name_problems(self, columns) -> list[str]:
        # Why these source columns can't be written as named under target_options (two of them
        # with one destination name), as messages; checked at pre-flight and on every run. Here,
        # a column named as one of Ferryman's own the pipeline writes (`reserved_columns`), so
        # pre-flight finds it rather than the first run's prepare (review of #453).
        # As the database compares names: on SQL Server's usual collation _RUN_ID is _run_id.
        fold = str.lower if self.names_ignore_case else str
        reserved = {fold(self.curated_name(c)) for c in self.reserved_columns()}
        return [
            f"source has a column named {column}, which collides with a curated column Ferryman writes to the "
            f"final table"
            for column in columns
            if fold(self.column_name(column)) in reserved
        ]

    @classmethod
    def lossy_columns(cls, columns: dict[str, str], key: list[str]) -> list[dict]:
        # The copied columns (name to canonical type) this destination's own types hold less of
        # than the source has, as data_loss entries, worked out from its type mapping alone, with
        # no connection: pre-flight shows them, and a run records any nobody acknowledged (#264).
        return []

    def connect_for_namespaces(self, config: dict) -> None:
        # A connection used only to list or create namespaces: some destinations refuse a
        # default namespace they must not write to, yet choosing another one starts here. The
        # default is a normal connect; a destination with such a guard overrides it, and the
        # result must not be used to write.
        self.connect(config)

    def list_namespaces(self) -> list[str]:
        return []

    def create_namespace(self, name: str) -> None:
        raise PipelineConfigError(f"{self.name} cannot create a namespace")

    # The Catalog (#214, #449), on an instance connected with connect_for_namespaces: one table a
    # pipeline writes, metadata only, never a row. None for a table it doesn't have (yet).
    def describe_table(self, namespace: str, table: str) -> TableDescription | None:
        raise PipelineConfigError(f"{self.display_name or self.name} can't describe a table")

    # A job's SQL step (#431), on an instance connected with connect(): whether this destination
    # has an engine to run SQL, and the run itself. The text is sent as it is, in one transaction
    # where the database has them for what it holds, committed at its end; the answer is the rows
    # the last statement reports, or None. `values` are the parameters the text names (#582): the
    # destination holds each on its session, in a statement of its own that binds it, and the text
    # gets only the fixed expression that reads it (parameters.render), never a value. An error the same SQL would meet again (its syntax, a
    # missing object, a refused permission, a constraint) is a PipelineConfigError carrying the
    # database's own words, which never leave Ferryman (jobs._sql_step); any other is raised as it is.
    runs_sql: bool = False

    def run_sql(self, sql: str, values: Mapping[str, Value] | None = None) -> int | None:
        raise PipelineConfigError(f"{self.display_name or self.name} can't run SQL")

    @abstractmethod
    def connect(self, config: dict) -> None: ...

    @abstractmethod
    def prepare_staging_table(
        self,
        staging_table: str,
        stream: str,
        current_schema: SourceSchema,
        primary_key_columns: list[str],
        type_change: TypeChangePolicy = TypeChangePolicy.STOP,
    ) -> SchemaChanges: ...

    @abstractmethod
    def write_staging(self, staging_table: str, records: Iterator[Record]) -> None: ...

    # The sources' texts this destination stages as they are (BaseSource.batch_text): each a text
    # its database reads back as the value the source held. Empty: it takes only records.
    reads_text: frozenset[str] = frozenset()

    def holds_as_text(self, source_type: str) -> bool:
        # Whether a column of this source type is held as plain text, whatever was written: it
        # lands from a batch as from a record when the record carried the batch's very text
        # (BaseSource.carried_as_text).
        return False

    def reads_column(self, source_type: str, text: str) -> bool:
        # Whether a column of this source type lands from a batch of this text as it lands from a
        # record. Not so where the destination holds the type as plain text: there a record's
        # value is written as Python made it (a list as JSON, a time in ISO 8601), which rows
        # loaded before hold, a key among them.
        return False

    def write_batch(self, staging_table: str, batch: Batch) -> None:
        # What write_staging does for records, for a batch of a text in reads_text: its rows are a
        # full read's, so none carries an operation and none leaves a column out.
        raise NotImplementedError

    @abstractmethod
    def merge_to_final(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        write_mode: WriteMode,
        delete_strategy: DeleteStrategy,
        refill: list[str] | None = None,
    ) -> WriteResult: ...

    @abstractmethod
    def apply_changes(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        delete_strategy: DeleteStrategy,
        full_snapshot: bool = False,
        refill: list[str] | None = None,
    ) -> WriteResult: ...

    @abstractmethod
    def cleanup_stale_staging_tables(self, active_pipeline_ids: list[str]) -> int: ...

    # Optional, and deliberately not abstract: an unimplemented destructive operation must
    # refuse rather than silently succeed.
    def drop_final_table(self, stream: str) -> None:
        raise NotImplementedError

    def drop_staging_table(self, staging_table: str) -> None:
        raise NotImplementedError

    def access_checks(self) -> list[AccessCheck]:
        # What these credentials may do as a destination, on a connected instance (#288): asked,
        # never tried. No table, schema or row is made to find out; what can't be asked is
        # answered as not checked. Default: nothing beyond connecting.
        return []

    def cancel(self) -> None:  # noqa: B027 (optional: the default does nothing)
        # As BaseSource.cancel: abort the destination call a timed-out run is blocked in.
        pass

    @abstractmethod
    def close(self) -> None: ...


def close_quietly(connector) -> None:
    # After a request's work is done or has failed: a close that fails changes neither.
    if connector is None:
        return
    try:
        connector.close()
    except Exception:
        pass
