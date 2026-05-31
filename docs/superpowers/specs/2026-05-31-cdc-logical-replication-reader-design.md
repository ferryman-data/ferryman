# CDC, Spec 2 — Postgres Logical-Replication Reader — Design

**Date:** 2026-05-31
**Status:** Approved (pending implementation plan)
**Sequence:** Second of two. Builds on Spec 1 (change-event plumbing: `Operation`,
`Record.operation`, `apply_changes`, executor CDC branch, CDC ⇒ MERGE validation).

## Goal

Make `PostgresSource` capture inserts/updates/deletes from Postgres logical
replication and emit them as op-tagged `Record`s, so a `read_strategy = CDC` pipeline
runs end-to-end (reader → staging → `apply_changes` → final) with resumable LSN
checkpointing. After this, CDC is the first strategy that propagates **deletes**.

## Scope

- **In:** wal2json-based logical-replication reader in `PostgresSource`; per-pipeline
  replication slot lifecycle; batch drain-and-stop; LSN checkpoint via a new
  `BaseSource.checkpoint()` + executor wiring; `PostgresSource` declares `CDC`.
- **Out:** initial snapshot of pre-existing rows (changes are captured from slot
  creation onward — seed with a `FULL_LOAD` run if needed); `REPLICA IDENTITY FULL`
  (default identity = PK is sufficient, since deletes only need the PK);
  CDC + `APPEND` event-log; non-Postgres CDC sources.

## Mechanism

psycopg2 logical replication.

> **Implementation note (deviation from the wal2json decision):** `debezium/postgres:16`
> does **not** ship wal2json (Debezium moved to `pgoutput`), and there's no reliable
> stock image that does. Rather than hand-decode the `pgoutput` binary protocol or
> build a custom image, v1 uses the built-in **`test_decoding`** plugin — present in
> the stock `postgres` image, requiring only `wal_level=logical`. Tests therefore run
> on `postgres:16-alpine` started with `-c wal_level=logical` (no debezium image).
> `test_decoding` emits text, so `_parse_change` parses its line format and coerces
> integer columns to int (so `record_key` matches other strategies; other types ride
> on Postgres literal coercion at insert). The parser is the only plugin-specific
> piece — production can swap to wal2json/pgoutput by replacing it.

- A **replication connection**:
  `psycopg2.connect(..., connection_factory=psycopg2.extras.LogicalReplicationConnection)`.
  Used only for `create_replication_slot` / `start_replication` / `send_feedback`.
- The existing **normal connection** (`connect()`) is still used for `discover()` and
  to read `pg_current_wal_lsn()`.

`PostgresSource.connect()` opens the normal connection as today. The CDC path in
`extract()` opens a replication connection for the duration of extraction and closes
it in `finally`.

## Slot lifecycle

- Name: `dr_slot_<pipeline.id.hex>` (32 lowercase hex chars; slot-name-legal, ≤63).
  Deterministic from the pipeline id, so it is never stored — the executor passes it
  into the CDC extract `state` (the source does not know the pipeline id).
- Created if missing (`create_replication_slot(slot, output_plugin='wal2json')`;
  ignore "already exists"). A new slot's start point is its creation LSN — pre-existing
  rows are not replayed (the documented no-snapshot cut).
- **Never auto-dropped.** A slot retains WAL until consumed; a long-stopped CDC
  pipeline can grow the source's disk. Documented operational hazard. Dropping a slot
  loses position, so cleanup is an explicit operator action, out of scope here.

## Batch drain-and-stop

The engine is batch, not a daemon. Each CDC run:

1. Read `upto_lsn = pg_current_wal_lsn()` on the normal connection.
2. `send_feedback(flush_lsn = prior_lsn)` (the last successfully-applied LSN from the
   checkpoint) to release WAL already durable; first run has no prior → skip.
3. `start_replication(slot_name, decode=True, start_lsn=prior_lsn or slot start,
   options={'format-version': '2', 'add-tables': '<schema.table>'})`.
4. Consume messages until the message LSN reaches `upto_lsn`, using a `select` with a
   short timeout as the idle guard (stop when caught up / idle). **Do not** send
   feedback for the newly consumed LSNs this run.
5. The run's end LSN is `upto_lsn` — everything through it has been drained, so the
   checkpoint advances to `upto_lsn` **even when zero changes were consumed** (empty
   runs must still release WAL). Close the replication connection.

Feedback for run N's LSN is sent at the **start of run N+1**, which only happens
because run N persisted its LSN on success — aligning slot advancement with apply
success without coupling extract/apply timing. A failed run leaves the checkpoint
unchanged; the next run re-consumes from the last good LSN, and reprocessed changes
collapse idempotently in `apply_changes` (Spec 1).

## wal2json (format-version 2) → Record

Each replication message payload is a JSON change object. Map by `action`:

- `I` (insert) / `U` (update) → `data` = `{column.name: column.value}` from `columns`;
  `operation = INSERT` / `UPDATE`.
- `D` (delete) → `data` = identity (old PK) columns; `operation = DELETE`.
- `B` / `C` / `M` (begin/commit/message) → skipped.

Filter to the pipeline's table (also passed to wal2json via `add-tables` as
defense-in-depth). `record_key`/`content_hash` are left empty — the executor computes
them (deletes carry the PK, so `record_key` resolves).

## Checkpoint contract

Add a concrete (non-abstract) method to `BaseSource`:

```python
def checkpoint(self) -> dict | None:
    return None
```

`PostgresSource` overrides it to return `{"lsn": <upto_lsn int>}` after a CDC extract
(the drained end position, advancing even on empty runs), else `None`. LSNs are stored
as ints (JSON-native; psycopg2 accepts int for `start_lsn` / `flush_lsn`).

Executor changes (`RunExecutor`):

- **`_build_extract_state`** gains a CDC branch: load the prior `checkpoint_data` dict
  from the last successful run; build `state = {"slot": dr_slot_<hex>, "lsn": prior_lsn_or_None, "table": <stream>}`.
  Returns `cursor_column = None` (the incremental max-tracking stays off for CDC).
- **On success:** `if read_strategy == CDC: cp = source.checkpoint(); if cp: run.checkpoint_data = cp`
  — called before `source.close()` in `finally`, while the source still holds the LSN.
  The incremental persistence path is unchanged.
- A small `_load_checkpoint(pipeline_id, run_id)` (mirrors `_load_cursor_value`,
  deterministic `queued_at desc, id desc`) returns the prior `checkpoint_data` dict.

`PostgresSource.extract` dispatches on `state`: `"slot" in state` → CDC path; else the
existing snapshot/incremental `SELECT` path. `supported_strategies` becomes
`[FULL_LOAD, INCREMENTAL, CDC]`.

## Error handling

- Replication connection failure / consume error → ordinary exception → run `FAILED`
  (retryable); the checkpoint is untouched, so the next run resumes safely.
- `create_replication_slot` "already exists" is expected and ignored.
- A CDC pipeline still requires `write_mode == MERGE` (Spec 1 validation); SOFT_DELETE
  is rejected pre-flight by capability validation.

## Testing (testcontainers; `debezium/postgres:16`)

- New `cdc_pg_config` fixture in `tests/connectors/conftest.py`: session-scoped
  `debezium/postgres:16` container (ships wal2json, `wal_level=logical`, REPLICATION
  user). Per-test reset must **drop leftover replication slots**
  (`pg_drop_replication_slot` for `dr_slot_%`) in addition to dropping schemas, or
  slots leak across tests. Existing tests stay on `postgres:16-alpine`.
- **Source CDC tests:** create table (PK); insert/update/delete; `extract` with a CDC
  `state` yields op-tagged `Record`s with correct `operation` and `data`; deletes carry
  the PK; resume from a stored LSN consumes only changes after it; drain-and-stop
  returns rather than blocking; `checkpoint()` returns the advanced LSN.
- **End-to-end:** a `CDC` pipeline through `RunExecutor` on the debezium container —
  run 1 creates the slot (captures nothing pre-existing); insert rows → run 2 applies
  them to the destination via Spec 1's `apply_changes`; delete a row → run 3 removes it;
  assert `checkpoint_data["lsn"]` advances across runs and the final table matches.

## Files

- `engine/src/dataroute/connectors/base.py` — `BaseSource.checkpoint()` default
- `engine/src/dataroute/connectors/sources/postgres.py` — CDC reader, slot handling,
  drain-and-stop, wal2json parsing, `checkpoint()`, `supported_strategies += CDC`
- `engine/src/dataroute/worker/executor.py` — CDC extract-state, slot name, CDC
  checkpoint persistence, `_load_checkpoint`
- `engine/tests/connectors/conftest.py` — `cdc_pg_config` fixture (+ slot cleanup)
- `engine/tests/connectors/test_postgres_cdc.py` — source CDC tests
- `engine/tests/connectors/test_postgres_e2e.py` — CDC end-to-end
- `engine/tests/worker/test_executor.py` — CDC checkpoint load/persist (SQLite, mock)

## Known limitations (review findings, accepted for v1)

- **`test_decoding` parser:** handles scalar columns; column names requiring quoting
  (spaces/uppercase) and `numeric`/`Decimal` **primary keys** are not coerced to match
  other strategies' `record_key` (integer PKs and text/uuid PKs do match). Swapping to
  wal2json removes these.
- **Transaction atomicity:** drain stops at `upto_lsn`, which can split a transaction
  across two runs. The destination has no cross-row atomicity guarantee anyway, and
  reprocessing is idempotent under `apply_changes`, so this is at-least-once, not lost
  data — but a run is not a transactional boundary.
- **Single slot per pipeline:** a CDC pipeline must not run concurrently with itself
  (Postgres rejects a second consumer of an active slot). The run-claim mechanism
  enforces one run per pipeline at a time.

## Open / deferred

- Initial snapshot + consistent handoff (Debezium-style) for backfilling pre-existing
  rows at the slot's LSN.
- `REPLICA IDENTITY FULL` to capture full old rows on update/delete.
- Slot cleanup / WAL-retention monitoring and automated slot teardown on pipeline
  deletion.
- CDC + `APPEND` immutable event-log output; non-Postgres CDC sources.
