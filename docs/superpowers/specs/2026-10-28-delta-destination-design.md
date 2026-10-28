# Delta destination on Azure Blob Storage / ADLS Gen2

A destination connector, `azureblob`, writing Delta tables to a container of an Azure Storage
account, with the same contract, write modes, delete strategies, CDC apply and schema evolution
as the Postgres destination. It shares the source's name, display name, settings and sign-in (a
SAS token or an Azure cloud credential), as `postgres` and `azuresql` do, and any Delta reader,
DataRoute's own Blob Storage source included, reads what it writes.

## Behavior

| | |
|---|---|
| Write modes | `APPEND`, `MERGE`, `REPLACE` |
| Delete strategies | `IGNORE`, `HARD_DELETE`, `SOFT_DELETE` (and the same matrix) |
| CDC | `apply_changes`: deletes, `TRUNCATE`, and columns an event left out take the newest value any event in the batch sent, else the table's current one |
| Dedup | on the pipeline's key: one row per key per run, newest by staging order |
| Curated columns | `_extracted_at timestamp NOT NULL` (UTC), `_deleted_at timestamp` (UTC) |
| Empty-snapshot guard | as Postgres |
| Schema evolution | add, widen, Stop or Rebuild (`2026-10-28-schema-evolution-design.md`), markers in the column's Delta metadata under `dataroute` |
| Namespaces | containers: the connection's, else listed for the pipeline to pick; never created |
| Table | a folder in the container, `/` nesting allowed (`sales/orders`) |

Every run's write is **one Delta commit**: the merge, the overwrite or the change batch. A
schema change before it is a commit of its own, and so is clearing a refill marker after it.

## Decisions

**Staging is local to the run.** `prepare_staging_table` makes a directory of its own for the
run, `<tmp>/<staging_table>-<random>`, holding a local Delta table; `write_staging` appends each
batch to it, typed as the final table's columns, plus `_dr_extracted_at`, `_dr_operation`,
`_dr_absent` (a list of column names) and `_dr_seq`. `drop_staging_table` and `close()` remove
it, and `cleanup_stale_staging_tables` removes another run's left on the same host by a crash,
unless its pipeline is active or its run still holds the directory's `flock`, the counterpart of
Postgres's advisory lock as the in-use test.
- Staging in the store would cost a commit per batch and a second copy in the account.
- The staging lock exists to stop a second run of a pipeline from dropping a live run's
  half-loaded staging table (`docs/decisions/engine-execution.md`). A staging table no other run
  can see needs no lock.
- Two runs merging into one table (a worker that lost its claim, still running) can't both commit
  from one version: delta-rs refuses the second with `CommitFailedError` (measured on Azurite),
  which is FAILED and retried, never `CONFIG_ERROR`, and the retry merges again from the new
  version. Each merge is a complete one, so either order leaves the table right.
- The worker needs local disk for one run's rows as compressed Parquet. `tempfile` honors
  `TMPDIR`; no setting of our own.

**Values are typed when they are staged,** in Python, per column, into the column's Arrow type.
A value that doesn't fit names its column, never the value (`PipelineConfigError`). A decimal is
rounded to the column's scale first (half away from zero, as Postgres and SQL Server round):
pyarrow refuses one with more digits rather than rounding it (measured). The rounding runs in an
80-digit context: Python's default 28 fails a 20-digit value quantized to 18 places, which fits.

**Types** (from the source schema's canonical Postgres names):

| Source | Delta |
|---|---|
| `smallint`, `integer`, `bigint` | `short`, `integer`, `long` |
| `numeric(p,s)` | `decimal(p,s)`, p at most 38; unbounded `numeric` is `decimal(38,18)` |
| `real`, `double precision` | `float`, `double` |
| `boolean` | `boolean` |
| `date` | `date` |
| `timestamp with time zone` | `timestamp` (UTC) |
| `timestamp without time zone` | `timestamp_ntz` |
| `bytea` | `binary` |
| `text`, `character varying(n)`, `character(n)`, `uuid`, `time`, `interval`, enums, anything else | `string` |
| `json`, `jsonb`, arrays | `string` holding JSON text |

Delta has no length on a string, so `varchar(n)` to `text` is no change at all. `timestamp_ntz`
needs the `timestampNtz` table feature (reader version 3, writer 7): a table with one is
unreadable to a Delta reader older than that.

**The merge** reads the staging table through deltalake's `QueryBuilder` (DataFusion), deduped
with `ROW_NUMBER() OVER (PARTITION BY <key> ORDER BY _dr_seq DESC)`, and streams the result into
`DeltaTable.merge` on `t.<key> = s.<key>`, identifiers double-quoted:
- `MERGE`: update when matched (clearing `_deleted_at`), insert when not.
- `APPEND`: insert when not matched; a refilling column is filled where it is NULL when matched.
- `REPLACE`: an overwrite of the table with the deduped rows, in one commit.
- `HARD_DELETE`: delete when not matched by the source; `SOFT_DELETE`: set `_deleted_at` when not
  matched by the source and still unset.
- Counts come from the merge's own metrics (`num_target_rows_inserted`, `_updated`, `_deleted`).
Strings compare as bytes: `abc` and `ABC`, `a` and `a `, are different keys.

**Change batches** go through the same merge in one commit: rows after the batch's last
`TRUNCATE`, the newest per key; a `DELETE` deletes when matched; a column some events left out
takes the newest value one sent (a window over `array_has(_dr_absent, …)`), else the table's.
A `TRUNCATE` under `HARD_DELETE` is "delete when not matched by the source", in the same commit,
so a reader never sees the table empty. As on Postgres, an empty snapshot under `HARD_DELETE`
deletes every row, and a change batch reports no skipped rows. Every condition is parenthesized:
DataFusion reads `a IS DISTINCT FROM 'x' AND b` as `a IS DISTINCT FROM ('x' AND b)` (measured).

**Schema evolution:**
- **Add:** `alter.add_columns`, nullable.
- **Widen** (`short` to `integer` to `long`, `float` to `double`, a decimal that keeps its scale
  and gains precision): delta-rs can't change a column's type, so the table is rewritten.
  The rewrite is an overwrite streamed through `QueryBuilder`, with the new schema, in one commit.
- **Rebuild, converted in place:** when every stored value converts and back unchanged, checked in
  DataFusion with `TRY_CAST` both ways, the rewrite casts it.
- **Rebuild, kept:** otherwise the rewrite carries the old column as `<column>_before_<yyyymmdd>`
  and adds a new, empty one.
- **Markers:** both columns are marked in their Delta field metadata (`dataroute`, the Postgres
  markers' text). The markers are set in the rewrite's own commit, so a rebuild and its marker
  land together. Measured: field metadata survives later merges, appends and added columns.
- **Clearing a marker** is a commit after the merge that filled the column. A crash between them
  leaves the marker, and the next run refills again, which changes nothing.
- **Never rebuilt:** a key column. There are no views.
- **One rewrite per run:** every change one run needs goes into a single rewrite. A rewrite reads
  and writes the whole table, and the old files stay until someone vacuums.
- **NOT NULL isn't mirrored.** Business columns are nullable; key columns are created NOT NULL,
  which delta-rs enforces (measured). This deviates from the rule "NOT NULL follows the source".
  delta-rs can drop a NOT NULL but can't add one, so mirroring it would mean a rewrite each time
  a source column became NOT NULL, for a constraint Delta readers don't use.

**Names:**
- Column names may be anything the source has: delta-rs writes spaces, dots, quotes, commas and
  `=` without column mapping (measured). Spark refuses some of them without column mapping
  (based on general knowledge, not tested here).
- The table is a folder path:
  - segments separated by `/`;
  - no empty segment, and none that is `.` or `..`;
  - none starting with `_` or `.`, which the Blob Storage source skips as hidden, and `_delta_log`
    among them;
  - 1,024 characters at most, Storage's limit for a blob name, less room for the file names.
  - declared once, as `target_schema`'s `pattern` with an `x-pattern-hint`, and checked on the
    name a pipeline actually writes (its stream's by default) on create and validate
    (`validation.check_target_table`) and in the wizard (`lib/targetName.ts`).
- **A folder that isn't free is refused** when the run prepares, as a `CONFIG_ERROR`: one holding
  files that aren't a Delta table, or one inside a Delta table.
- **A Delta table already there** is written to as it is, as on Postgres: its columns are
  reconciled.

**Sign-in, connections and errors:**
- **Sign-in** is the source's: a SAS token (Read, Add, Create, Write and List; Delete to drop the
  table when its pipeline is deleted) or an Azure cloud credential with Storage Blob Data
  Contributor. The token is made at connect and passed to delta-rs as `bearer_token`. An Entra
  token lasts about an hour (based on general knowledge), so a run longer than that fails at its
  commit and is retried; documented as a limit.
- **Connections:** listing, the folder checks and the drop go through the source's pinned,
  signed `_BlobService` after `check_endpoint`. delta-rs makes its own connections to
  `<account>.blob.core.windows.net`, unpinned, the documented exception it already is for reads.
- **Shared code:** the connection code moves into `connectors/blob.py`, as the SQL Server code
  moved into `connectors/sqlserver.py`. That covers `_BlobService`, `_delta_location` and its
  account-key refusal, and `_delta_reason`.
- **Errors:**
  - `CommitFailedError` is FAILED, retried. It must be caught before `DeltaError`, its base class.
  - Any other `DeltaError` is `CONFIG_ERROR`.
  - An `OSError` is a retried `ConnectionError`.
  - No message may carry the SAS.
- **Cancel** takes effect between staged batches. A merge or rewrite already running can't be
  interrupted, and finishes.
- **Dropping the table** (pipeline delete with its table) deletes every blob under the folder.

## Tests

- **Azurite:** destination tests run against Azurite with a container SAS.
- **The Azurite pin moves to 3.37.0.** Measured: 3.35.0, the source tests' pin, refuses every
  commit after version 1 with "Invalid table version: 1", with a SAS or the account key, while
  3.37.0 commits any number. The shared `azurite` fixture moves, and the source's tests must still
  pass on it.
- **End to end:** a Postgres table into Delta through the executor, and that table read back
  through the Blob Storage source.

## Not verified here

- **ADLS Gen2** (hierarchical namespace): Azurite has none. delta-rs writes through the Blob
  endpoint, which a hierarchical account also serves, but its conditional commits there are
  unverified. A real account needs checking before release.
- **A real cloud credential**, and **a run longer than its token's lifetime.**

## Out of scope

- Partitioning, Z-order, column mapping, deletion vectors, liquid clustering.
- Table maintenance:
  - `OPTIMIZE` and `VACUUM` are the operator's;
  - every run adds files, and `REPLACE` and rewrites leave the old ones until a vacuum;
  - delta-rs writes a checkpoint every 100 commits by default.
- Writing CSV, Parquet or JSON files.
- Creating containers.
