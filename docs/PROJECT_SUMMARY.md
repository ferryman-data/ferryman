# DataRoute Engine — Project Summary

Running summary of the work in this development arc. Started at commit `737863a`
(75 tests, an unrunnable scaffold); current with **576 tests passing**. The engine is
now a working Postgres→Postgres ELT engine supporting FULL_LOAD, INCREMENTAL, and CDC
end-to-end.

Design specs for each feature live in `docs/superpowers/specs/`.

## 1. Harsh code review + fixes (`7cb3246`)
Reviewed `engine/`; found 11 issues + 5 follow-ups, fixed all (TDD): infinite retries,
executor crash / leaked claims, model↔migration enum drift, missing `server_default`,
no claim heartbeat, single long-lived session, duplicated staging naming,
`Optional`→`X | None`, evaluator naive/aware datetime crash, stale docs, non-idempotent
tenant seed; plus worker re-claiming terminal runs and retries on paused pipelines.

## 2. Housekeeping (`de4f15c`, `c097bfa`)
`.gitignore` for superpowers artifacts; IDE module config; fast-forwarded onto `main`.

## 3. Postgres connectors (`996e396` spec, `8585804`)
First concrete connectors: `PostgresSource` (FULL_LOAD via server-side cursor) and
`PostgresDestination` (staging + `merge_to_final` for APPEND/MERGE/REPLACE,
IGNORE/HARD_DELETE, stale-staging cleanup). Fixed a contract gap: `discover(stream)`.
Tested against real Postgres via testcontainers.

## 4. Incremental extraction (`950f29f` spec, `7996ad0`)
`read_strategy = INCREMENTAL`: cursor column in `Pipeline.read_config`, watermark in
`checkpoint_data`, boundary derived from `write_mode` (`>=` MERGE/REPLACE, `>` APPEND),
persisted only on success.

## 5. Capability validation (`3d43a2e`)
Pre-flight `validate_capabilities` rejecting unsupported read_strategy / write_mode /
delete_strategy before connecting; added `supported_delete_strategies` to destinations.

## 6. CONFIG_ERROR terminal state (`d39d1e1`)
Non-retryable `RunStatus.CONFIG_ERROR` via a `PipelineConfigError` exception;
misconfiguration fails terminally instead of burning retries.

## 7. Secret resolution (`7c4ed32` spec, `93bcae0`)
`kv:<key>` config references → `DATAROUTE_SECRET_<KEY>` env vars via `EnvSecretResolver`,
resolved in the executor before `connect()`, never persisted. Moved `PipelineConfigError`
to `dataroute/errors.py`.

## 8. CDC Spec 1 — change-event plumbing (`b711376` spec, `feb1806`)
Core-model support for inserts/updates/deletes: `Operation` enum, `Record.operation`,
staging `_dr_operation` + identity `_dr_seq`, a separate `apply_changes` destination
path (collapse last-per-key by `_dr_seq`, then upsert/delete), executor CDC branch,
CDC ⇒ MERGE validation. Plumbing only — not yet runnable end-to-end.

## 9. Second harsh review — data-loss fix (`531d807`)
Caught two unguarded data-loss combinations: **`INCREMENTAL + HARD_DELETE`** (deletes
every unchanged row each run) and **`INCREMENTAL + REPLACE`** (truncates the table to
the last batch) — a test had even blessed the bad combo. Added matrix validation
(REPLACE → FULL_LOAD; HARD_DELETE → FULL_LOAD or CDC). Also: cursor-column check moved
before `connect()`; deterministic checkpoint tiebreak; a **migration test against real
Postgres** (`alembic upgrade head`); and a full CLAUDE.md refresh (terminal/retryable
contract, at-least-once / APPEND-not-idempotent caveat, the strategy/mode matrix
invariants, connector data conventions, testcontainers reality).

## 10. CDC Spec 2 — logical-replication reader (`a957f3f` spec, `84fc48c`)
`PostgresSource` reads Postgres logical replication and emits op-tagged records — **CDC
propagates deletes end-to-end** (the first strategy that does). Per-pipeline replication
slot `dr_slot_<hex>` (created if missing, never auto-dropped), batch drain-and-stop to
`pg_current_wal_lsn()`, LSN checkpoint via a new `BaseSource.checkpoint()`. **Deviation
from the spec's wal2json decision:** no stock image ships wal2json, so it first used
the built-in `test_decoding` plugin — **later swapped to `wal2json`** (format-version 2;
tests build a `postgres:16 + postgresql-16-wal2json` image, `engine/tests/wal2json/
Dockerfile`). wal2json gives one JSON change per message with native-typed values, so
`_parse_change` is a small `json.loads` — no text parsing or integer coercion. Fixed
`write_staging` to handle PK-only DELETE rows (columns default to NULL).

## 11. CDC review fix (`32ef815`)
Caught a self-inflicted bug: `send_feedback(flush_lsn=prior)` was sent *before*
`start_replication`, which psycopg2 silently no-ops, so the slot's `confirmed_flush`
never advanced and **WAL was never released** (unbounded disk growth). Moved feedback
after `start_replication`; added a slot-advance regression test (verified it fails the
buggy ordering).

## 12. Destination table management (`a347bf2` spec, this commit)
Reworked the destination so it works on real targets (review items #1–#3):
upsert on the **business primary key** (composite `ON CONFLICT`), final table holds
only business columns + a unique-on-PK constraint (**no `_dr_` columns** — works with
pre-existing user tables); staging keeps its `_dr_` instrumentation. **Schema
mirroring** in `prepare_staging_table`: add new columns, widen compatible type changes,
**hard-error (`CONFIG_ERROR`) on incompatible/narrowing**, never drop. `discover` now
returns full DDL types via `format_type` (length/precision/arrays preserved);
custom/enum types are created as `text`. MERGE/CDC require non-empty
`primary_key_columns`. Dropped the content-hash skip-unchanged optimization. Revises
the earlier `_dr_record_key`-in-final design; CLAUDE.md updated. A **non-empty primary
key is now required for every pipeline** (all modes) and **all write modes dedup on it**
— MERGE/CDC `ON CONFLICT DO UPDATE`, APPEND/REPLACE `ON CONFLICT DO NOTHING` — so a
retry, a `>=` incremental boundary, or a reset watermark never produces a duplicate
row (closes the earlier "APPEND isn't idempotent" gap). Within a single batch,
duplicate PKs are also collapsed (most-recent by `_dr_seq` wins) via a shared
`_latest_per_key` used by both `merge_to_final` and `apply_changes` — fixing the
latent "ON CONFLICT cannot affect row a second time" error MERGE hit on a coarse PK.
A later review found the row-hashing (`record_key`/`content_hash`) was dead after the
PK rewrite — written to staging, never read — and `compute_content_hash` crashed on
`bytea`/binary columns (`json.dumps` of `bytes`), failing any table with one. Removed
the hashing entirely (`records.py` is now just the `Record` dataclass; staging keeps
`_dr_extracted_at`/`_dr_operation`/`_dr_seq`), fixing the crash and dropping dead work.
Added hypothesis property tests for the `_is_widening` matrix.

## 13. COPY-based staging bulk load (this commit)
Replaced `write_staging`'s `execute_values` with `COPY … FROM STDIN` (text format) for
throughput. COPY ships text, bypassing psycopg2's value adapters, so `_copy_field`
hand-serializes every value to Postgres text: `bytes`→`\x<hex>`, `dict`/json-column
`list`→`json.dumps`, array-column `list`→a `{…}` array literal (recursive, with
element quoting/escaping and `NULL` elements), datetimes→isoformat, then a single
text-format field escape. A Python `list` is ambiguous (array vs json), so
`write_staging` reads each column's `information_schema.data_type` and classifies it
`array`/`json`/`scalar` before serializing. Empty-string ≠ NULL is preserved (`\N` is
the only null token). Added 15 pure-serializer unit tests and real-Postgres round-trip
tests for `bytea`, nested `jsonb`, `int[]`, `text[]` (elements with comma/`"`/`\`/NULL),
an all-NULL row, and a merge-to-final on a `bytea`+`jsonb` table — the exotic types had
**no prior round-trip coverage**, so this both adds COPY and closes that gap.

## 14. Source primary-key discovery + validation (this commit)
A second, source-aware pre-flight check, `validate_source_primary_key`, run by the
executor after `discover()` and before `prepare_staging_table` (still pre-flight — no
tables/data yet; the one config check that needs the live source). It verifies every
configured PK column exists in the discovered schema, then calls a new
`BaseSource.has_unique_key(stream, cols)` (default `None`). `PostgresSource` implements
it structurally: query `pg_index` for a **non-partial, non-expression** unique index
whose columns are a **subset** of the PK (a unique key on a subset proves the PK is
unique). Tri-state: `True` → ok; `False` (base table with no covering unique key) →
`PipelineConfigError`/`CONFIG_ERROR`, because dedup-on-PK would otherwise silently
collapse distinct rows on FULL_LOAD; `None` (view/matview/foreign table/missing — can't
structurally verify) → trust the config and proceed (keeps view sources usable). A data
scan (`GROUP BY pk HAVING count > 1`) was rejected as a per-run gate (full aggregate
every run). Tests: validation unit (missing column, not-unique, unique, unknown),
real-Postgres `has_unique_key` (PK, composite PK, UNIQUE constraint, subset-covers-
superset, no-key, partial index ignored, expression index ignored, view → None, missing
→ None), and executor integration (not-unique and absent-column both → CONFIG_ERROR
before staging).

## 15. NOT-NULL mirroring + discover type-fidelity fix (this commit)
Found drift while implementing: `discover` used `information_schema.columns.data_type`,
which returns coarse types — `character varying` (no length), `numeric` (no precision),
and **`ARRAY`** for any array column (so array columns were created as `text` in
staging/final). CLAUDE.md claimed `format_type` "preserved length/precision/arrays"; it
didn't, and nothing exercised the path (COPY round-trip tests hand-fed the schema). Fixed
`discover` to a single `pg_attribute` query returning `format_type` + `attnotnull`, so
`varchar(10)`/`numeric(10,2)`/`integer[]` are preserved and both sides now compare
`format_type` like-for-like. `SourceSchema` gained `not_null: set[str]` (kept `columns`
shape, so the ~20 tests building `SourceSchema(columns=…)` still work).

NOT-NULL mirroring (final table only — staging stays nullable for CDC DELETE PK-only
rows): create emits `NOT NULL` for source-not-null columns; on reconcile, added columns
stay nullable (existing rows have no value), a tightened column gets `SET NOT NULL` after
a `WHERE col IS NULL LIMIT 1` pre-check (existing NULLs → `CONFIG_ERROR`), a loosened
column gets `DROP NOT NULL`; PK columns skipped. Defaults and CHECK deliberately not
mirrored (useless/misleading in a sink). Tests: real-PG discover fidelity + not_null
capture; create-mirrors, staging-stays-nullable, added-column-nullable, tighten-clean,
tighten-with-NULLs-raises, loosen.

## 16. Array-through-discover end-to-end test (this commit)
Closes the coverage gap from §13/§15: an executor-level e2e test
(`test_array_types_through_discover_end_to_end`) runs a FULL_LOAD MERGE on a source
table with `text[]`/`int[]`/`jsonb`/`bytea` columns through the **real**
`PostgresSource.discover` (`format_type`) → `prepare_staging_table` → COPY →
`merge_to_final`, then asserts the destination final table is built with real
array/jsonb/bytea types (not `text`) and that values round-trip (array elements with
comma/`"`, plus a fully-NULL row). The COPY round-trip tests (§13) hand-fed the schema;
this proves the discovered path end-to-end now that arrays survive `discover` (§15).

## 17. Connector config-schema validation (this commit)
`config_schema` was declared on both connectors but never validated — a missing/misspelled
config key surfaced as a connect-time exception → `FAILED` (retryable, burning
`max_retries`) instead of terminal `CONFIG_ERROR`. Added `validate_connector_config`
(`jsonschema`, new runtime dep): validates the **resolved** config against the connector's
`config_schema` right before `connect()`, raising `PipelineConfigError` → `CONFIG_ERROR`.
A connector with no/empty schema (or a test mock) is skipped via an `isinstance(schema,
dict)` guard. The executor now splits resolve → validate → connect for both source and
destination. Tests: valid passes, missing-required raises, wrong-type raises, no-schema
no-op, the real `PostgresSource` schema, and an executor integration test (invalid config
→ `CONFIG_ERROR`, `connect` not called).

## 18. CDC server-side table filter (this commit)
`_extract_cdc` previously decoded every table's WAL and filtered in Python; `start_replication`
now passes wal2json's `add-tables=<schema>.<table>`, so the server only decodes the configured
table — meaningful savings on busy multi-table sources. The `_parse_change` schema/table filter
is kept as a correctness backstop. Tests: a mock-based TDD driver asserting the `add-tables`
option is passed (no Docker), and a real two-table CDC test (`cdc_pg_config`) proving an insert
into a non-configured table is not streamed.

## 19. Curated `_extracted_at` in the final table (this commit)
`_dr_extracted_at` was a staging-only column dropped at merge — the extraction timestamp
never reached the curated/final table. Per request, the final table now always carries
`_extracted_at timestamptz` (the UTC read time, sourced from staging's `_dr_extracted_at`)
for downstream consumers. It is deliberately **not** `_dr_`-prefixed (it's exposed), so a
source column named `_extracted_at` is rejected (`PipelineConfigError` at the top of
`prepare_staging_table`). Fresh creates make it `NOT NULL DEFAULT now()` (DataRoute always supplies it explicitly; the default only backstops non-DataRoute inserts); pre-existing final tables get it added nullable (historical rows have no value).
`merge_to_final`/`apply_changes` insert it with the business columns; **MERGE/CDC refresh it
on upsert** (so MERGE is now always `DO UPDATE`, even for an all-PK table), **APPEND/REPLACE
keep the first write's value** (`DO NOTHING`). This reverses the earlier "final holds only
business columns" stance for exactly one curated column. Tests: column created, merge
populates, MERGE refreshes on re-extract, APPEND keeps first, pre-existing table gets the
column, source-collision rejected, CDC apply populates.

## 20. Low-effort connector fixes (this commit)
Two contained gaps from the inventory:
- **Missing source table → clear error:** a non-existent/typo'd `stream` made `discover` return
  empty columns, surfacing as the confusing "primary_key_columns do not exist." The executor now
  checks for an empty discovered schema right after `discover()` → `CONFIG_ERROR` (`"not found"`).
- **Exotic array element types:** COPY array serialization fell back to `str()` for non-numeric
  elements, silently corrupting `bytea[]` (Python `bytes` → `b'...'` repr). Added `_array_element_text`
  (`bytes`→`\x<hex>`, datetime/date/time→isoformat, else `str`) so `bytea[]`/`timestamptz[]`/`uuid[]`
  round-trip. Tests: datetime/uuid element unit tests, a real-Postgres `bytea[]` round-trip (incl. a
  NULL element), and an executor missing-table test.

(Streaming COPY — buffering the whole batch in a `StringIO` — was left deferred: batches are already
bounded at `batch_size`, so the memory win is marginal.)

## 21. CDC slot cleanup + streaming COPY (this commit)
- **CDC slot auto-cleanup (#6):** replication slots were never dropped (WAL/disk hazard).
  Added `BaseSource.cleanup_stale_slots(valid_pipeline_id_hexes)` (default no-op);
  `PostgresSource` drops **inactive** `dr_slot_*` slots whose hex is no longer an existing
  CDC pipeline. The executor calls it every run with the hexes of all CDC pipelines (so a
  deleted/no-longer-CDC pipeline's slot is reclaimed; a paused-but-existing CDC pipeline
  keeps its slot, and the currently-running pipeline's slot is never dropped). Opportunistic
  like staging cleanup — only runs when some pipeline runs against that DB; the last CDC
  pipeline on a DB still needs a manual drop. Tests: real-PG cleanup (drops unknown, keeps
  valid), executor calls it on a run.
- **Streaming COPY (#8):** `write_staging` no longer buffers the whole batch in a `StringIO`;
  `_CopyLineReader` adapts a lazy line generator to the `read(size)` interface `copy_expert`
  pulls from. Pure refactor (identical bytes); existing COPY correctness tests are the guard,
  plus a 5000-row large-batch test exercising multi-chunk reads.

## Current capabilities

- **Strategies:** FULL_LOAD, INCREMENTAL, CDC (all Postgres→Postgres, end-to-end).
- **Write modes:** APPEND, MERGE, REPLACE; delete strategies IGNORE, HARD_DELETE
  (SOFT_DELETE rejected pre-flight).
- **Safety:** capability + strategy/mode matrix validation; `CONFIG_ERROR` (terminal,
  non-retryable) vs `FAILED` (retryable); at-least-once delivery with idempotent MERGE/
  CDC applies (APPEND is not idempotent — documented).
- **Secrets:** `kv:` references resolved from env, never persisted.
- **Testing:** control-plane logic on SQLite; connectors/migrations/CDC on real Postgres
  via testcontainers (Docker required — they skip without it).

## 22. CDC initial-snapshot bootstrap (this commit)
A new CDC pipeline captured only changes after slot creation — pre-existing rows were
never backfilled (you had to seed with a separate FULL_LOAD run, with a consistency gap).
Now the first CDC run (detected by `state["lsn"] is None`) snapshots the pre-existing rows
(`SELECT *`, tagged `operation=INSERT`) before streaming, via a refactored shared
`_yield_rows` helper (used by both `_extract_query` and the new `_snapshot`). The snapshot
is taken after slot creation (as-of ≥ the slot's consistent point) and streaming replays
from the consistent point; the overlap is applied twice but is idempotent on the PK
(DataRoute's core guarantee), so no exported-snapshot/`SET TRANSACTION SNAPSHOT` plumbing
is needed. Keyed off `lsn is None` (not slot existence) so a bootstrap that fails before
applying re-snapshots on retry. The executor is unchanged — snapshot rows stage first
(lower `_dr_seq`), streamed changes win the collapse, one `apply_changes`. Tests:
source-level (pre-existing rows snapshotted as INSERTs on run 1, only the new change on
run 2) and a real-PG e2e (run 1 backfills pre-existing rows into the destination, run 2
streams a new change). Removes the "seed with FULL_LOAD" requirement.

## 23. Azure SQL / SQL Server source connector (this commit)
First non-Postgres connector: `AzureSqlSource` (`name="azuresql"`), source-only,
FULL_LOAD + INCREMENTAL, SQL auth over TLS via `pyodbc` + ODBC Driver 18. Surfaced the
implicit contract that `SourceSchema` type strings are **Postgres-dialect** (consumed by
the destination's `_ddl_type`, else → `text`), so `discover` translates SQL Server types
to canonical Postgres names (`_sqlserver_to_pg_type`). `has_unique_key` mirrors the
Postgres source (sys.indexes, subset-covers, view/missing → None) so the PK pre-flight
covers it; NOT NULL + type fidelity flow downstream unchanged. INCREMENTAL falls out of
the generic executor cursor handling. `pyodbc` is an **optional** dep (`[azuresql]`)
installed in the worker image (msodbcsql18 + unixODBC added to `Dockerfile.worker`);
imported **lazily** in `connect()` so registry autodiscovery works on hosts without the
native driver. Tests: pure-logic units (type mapping incl. case-insensitivity/`max`→text,
connection-string builder with defaults, bracket-escaping extract-query builder) run
everywhere; real-SQL-Server integration tests (`mssql_config` testcontainer fixture)
`pytest.skip` on a host without pyodbc+Docker. **Verified against a real
`mcr.microsoft.com/mssql/server:2022-latest` container** by running pytest inside the
driver-equipped worker image (Docker socket mounted so testcontainers spawns SQL Server
as a sibling, reached via `host.docker.internal`): **45 passed** — confirming the type
mapping against live `INFORMATION_SCHEMA`, full/incremental `extract`, and `has_unique_key`.
The repeatable command is in CLAUDE.md (Commands). Also verified the worker image builds
on arm64 with msodbcsql18 + unixODBC and `pyodbc.drivers()` lists "ODBC Driver 18 for SQL
Server".

## Deferred / known gaps

- CDC + APPEND immutable event-log output.
- `pgoutput` as an alternative to wal2json.
- CDC bootstrap re-snapshots on every failed retry (no partial-snapshot resume).
- Multi-column incremental cursors.
- Remote secret backends (Vault, cloud KV).
- `Pipeline.active_run_id` is never set (documented v1 gap; single-scheduler-safe).
