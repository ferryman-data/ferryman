# Postgres Connector — Design Spec

**Date:** 2026-05-29
**Status:** Approved (pending implementation plan)

## Goal

Give the engine its first concrete connector pair so a Postgres→Postgres pipeline
runs end-to-end. The connector registry is currently empty, so any real run raises
`KeyError` in the executor. This delivers `PostgresSource` and `PostgresDestination`,
both registered under `name = "postgres"` and auto-discovered by
`ConnectorRegistry.autodiscover()`.

## Scope

- **In:** Postgres source (`FULL_LOAD` extraction) and Postgres destination
  (staging + `merge_to_final` for `APPEND` / `MERGE` / `REPLACE`, delete strategies
  `IGNORE` / `HARD_DELETE`), plus stale-staging cleanup. Tests against real Postgres
  via testcontainers.
- **Out (v1):** incremental / CDC / change-tracking extraction; `SOFT_DELETE`;
  secret resolution for `kv:`-prefixed config values; cross-type-system DDL mapping
  (both sides are Postgres).

These cuts are deliberate. Each is called out again inline where relevant.

## Prerequisite contract fix

`BaseSource.discover(self) -> SourceSchema` takes no stream argument, but the
executor calls `source.discover()` and uses the result for `pipeline.stream`. A
real source connects to a database with many tables and cannot know which one to
reflect. Before implementing the connector, change the contract:

- `connectors/base.py`: `discover(self, stream: str) -> SourceSchema`
- `worker/executor.py`: call `source.discover(pipeline.stream)`
- `tests/connectors/test_base.py`: update the concrete test source signature

`stream` is the dataset/table name (Airbyte/Singer sense), not a streaming-vs-batch
flag — batch vs. streaming is tracked by `supports_batch` / `supports_streaming`.

## Driver

Use `psycopg2` directly (already a dependency via `psycopg2-binary`). The connector
operates on the **external** tenant database, which is distinct from the engine's
own control-plane database (SQLAlchemy). Raw psycopg2 with explicit SQL keeps the
connector self-contained. All identifiers (table/column names) are composed with
`psycopg2.sql.Identifier` / `SQL` — never string-interpolated — to prevent injection.

## Metadata columns

Staging and final tables both carry the source's data columns plus three
engine-metadata columns, prefixed `_dr_` to avoid collision with source columns:

| Column            | Type          | Purpose                                   |
|-------------------|---------------|-------------------------------------------|
| `_dr_record_key`  | `text`        | SHA-256 of sorted PK values (from engine) |
| `_dr_content_hash`| `text`        | SHA-256 of non-PK values (change detect)  |
| `_dr_extracted_at`| `timestamptz` | extraction timestamp                      |

The final table gets `UNIQUE(_dr_record_key)`. Upserts key on `_dr_record_key`
(the hash of the PK values), which sidesteps composite-`ON CONFLICT` handling and
matches the engine's existing `compute_record_key` contract.

## PostgresSource

File: `engine/src/dataroute/connectors/sources/postgres.py`, `name = "postgres"`.

Class attrs: `version`, `supported_strategies = [ReadStrategy.FULL_LOAD]`,
`config_schema` (host, port, dbname, user, password, sslmode, schema).

- **`connect(config: dict)`** — open a psycopg2 connection from config keys
  `host, port, dbname, user, password, sslmode`, plus `schema` (default `"public"`)
  retained for qualifying stream names. Config values are used literally. The
  `kv:`-prefix secret convention seen in model tests has no resolver in the engine;
  **secret resolution is out of scope** and noted as a known gap.
- **`discover(stream) -> SourceSchema`** — query `information_schema.columns` for the
  stream's table, ordered by `ordinal_position`. Return
  `SourceSchema(stream, columns={column_name: data_type})` where `data_type` is the
  Postgres canonical type string.
- **`extract(stream, state) -> Iterator[Record]`** — `SELECT *` from the stream via
  a **named server-side cursor** with a set `itersize`, so rows stream instead of
  buffering the whole table in memory. Yield one `Record` per row:
  `data=dict(column -> value)`, `extracted_at=now(UTC)`, `record_key=""`,
  `content_hash=""` (the executor recomputes both — verified in
  `worker/executor.py`). `state` is ignored: **v1 is `FULL_LOAD` only.**
- **`close()`** — close cursor/connection; idempotent and exception-safe (the
  executor calls `close()` in a `try/except: pass`).

Stream naming: a stream may be schema-qualified (`"public.users"`) or bare
(`"users"`). Parse into `(schema, table)`, defaulting schema to the connection's
configured schema.

## PostgresDestination

File: `engine/src/dataroute/connectors/destinations/postgres.py`, `name = "postgres"`.

Class attrs: `version`, `supported_write_modes = [APPEND, MERGE, REPLACE]`,
`config_schema` (same shape as the source).

- **`connect(config)`** — same connection handling as the source.
- **`prepare_staging_table(staging_table, stream, current_schema)`** —
  receives the already-resolved staging table name (`staging_table_name()` is owned
  by the executor). Steps:
  1. `DROP TABLE IF EXISTS <staging_table>` then `CREATE TABLE <staging_table>` with
     columns from `current_schema.columns` (each Postgres `data_type` passed through
     a small mapping; unknown / unbounded `character varying` → `text`) plus the
     three `_dr_` metadata columns.
  2. `CREATE TABLE IF NOT EXISTS <stream>` with the same data + metadata columns and
     `UNIQUE(_dr_record_key)`, so `merge_to_final` always has a target (auto-create
     target, standard ELT behavior).
- **`write_staging(staging_table, records)`** — bulk insert with
  `psycopg2.extras.execute_values`, mapping each `Record` to its data columns (in
  source-schema order) plus `_dr_record_key`, `_dr_content_hash`, `_dr_extracted_at`.
- **`merge_to_final(staging_table, stream, primary_key_columns, write_mode, delete_strategy) -> WriteResult`** —
  let `N` = staged row count.
  - `APPEND` → `INSERT INTO <stream> (...) SELECT ... FROM <staging>`;
    `records_written = N`, `records_skipped = 0`.
  - `REPLACE` → `TRUNCATE <stream>` then insert all; `records_written = N`,
    `records_skipped = 0`.
  - `MERGE` →
    `INSERT INTO <stream> (...) SELECT ... FROM <staging>
     ON CONFLICT (_dr_record_key) DO UPDATE SET ...
     WHERE <stream>._dr_content_hash <> EXCLUDED._dr_content_hash`.
    `DO UPDATE SET` assigns every data column plus `_dr_content_hash` and
    `_dr_extracted_at` from `EXCLUDED` (`_dr_record_key` is the conflict key, left
    unchanged).
    `records_written = cursor.rowcount` (inserts + real updates; unchanged-hash rows
    are not counted), `records_skipped = N - records_written`.
  - **Delete strategy** (applied after the write, full-load semantics):
    - `IGNORE` → no-op.
    - `HARD_DELETE` →
      `DELETE FROM <stream> WHERE _dr_record_key NOT IN (SELECT _dr_record_key FROM <staging>)`.
    - `SOFT_DELETE` → **raise `NotImplementedError`** (explicit, not silent).
  - `bytes_written = 0` (not tracked in v1; the executor does not persist it).
- **`cleanup_stale_staging_tables(active_pipeline_ids) -> int`** — list tables named
  `_dr_staging_%` in the schema; drop each whose hex suffix is not among
  `active_pipeline_ids` with dashes stripped (to match `staging_table_name`'s
  dash-free hex). Return the count dropped.
- **`close()`** — same contract as the source.

## Type mapping

Because both ends are Postgres, `information_schema.data_type` strings are largely
valid DDL types. A small dict maps the common cases
(`integer`, `bigint`, `boolean`, `numeric`, `text`, `timestamp with time zone`,
`timestamp without time zone`, `date`, `jsonb`, `uuid`, `double precision`, …);
`character varying` without a length and any unrecognized type fall back to `text`.

## Testing

Add `testcontainers` as a dev dependency. Tests run against a real Postgres.

- **Fixture** `postgres_url` in `engine/tests/connectors/conftest.py`: starts a
  Postgres container, yields a connection URL/params, tears it down. If Docker is
  unavailable the container start fails and the fixture calls `pytest.skip(...)`, so
  the existing fast SQLite unit suite is unaffected.
- **Coverage:**
  - `discover()` round-trips a created table's columns.
  - `extract()` yields all rows with correct `data`.
  - `prepare_staging_table()` creates both staging and final tables with metadata
    columns and the unique constraint.
  - `write_staging()` + `merge_to_final()` for `APPEND` (count), `REPLACE`
    (replaces contents), `MERGE` (insert + update counts).
  - `MERGE` with an unchanged `_dr_content_hash` reports `records_skipped`.
  - `HARD_DELETE` removes rows whose key is absent from staging; `IGNORE` leaves
    them; `SOFT_DELETE` raises `NotImplementedError`.
  - `cleanup_stale_staging_tables()` drops only inactive staging tables.
  - End-to-end: drive the real `RunExecutor` with the registry against the container
    for a `FULL_LOAD` → `MERGE` happy path.
- Connector tests use concrete subclasses (the real classes), not mocks of the ABC,
  per project testing conventions.

## Files

- `engine/src/dataroute/connectors/sources/postgres.py` (new)
- `engine/src/dataroute/connectors/destinations/postgres.py` (new)
- `engine/tests/connectors/conftest.py` (new — `postgres_url` fixture)
- `engine/tests/connectors/test_postgres_source.py` (new)
- `engine/tests/connectors/test_postgres_destination.py` (new)
- `engine/tests/connectors/test_postgres_e2e.py` (new — executor integration)
- `engine/pyproject.toml` (add `testcontainers` to the dev dependency group)

## Open / deferred

- Secret resolution (`kv:` references) — needs a resolver layer; separate work.
- Incremental / CDC / change-tracking extraction (uses `state` + `checkpoint_data`).
- `SOFT_DELETE` (would add a `_dr_deleted boolean` convention to the final table).
- Cross-database type mapping for non-Postgres sources feeding a Postgres
  destination — only matters once a non-Postgres source exists.
