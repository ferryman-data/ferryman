# CDC, Spec 1 — Change-Event Plumbing — Design

**Date:** 2026-05-31
**Status:** Approved (pending implementation plan)
**Sequence:** First of two specs. Spec 2 adds the Postgres logical-replication reader.

## Goal

Make change events (insert / update / **delete**) representable and applicable in the
engine's core model, so a later CDC source can feed them through the existing
two-phase pipeline. This spec adds the plumbing only; no CDC source exists yet, so
it is validated in isolation (hand-built op-tagged records), not end-to-end.

## Scope

- **In:** `Operation` enum; `Record.operation`; a staging operation + ordering column;
  a new `apply_changes` destination path (separate from `merge_to_final`); executor
  branching for `read_strategy == CDC`; `delete_strategy` semantics for CDC deletes;
  validation that CDC pipelines use `write_mode == MERGE`.
- **Out:** the CDC source / logical-replication reader and LSN checkpointing (Spec 2);
  CDC + `APPEND` immutable event-log output (deferred); `SOFT_DELETE`.

## Operation on records

New enum in `enums.py`:

```python
class Operation(str, enum.Enum):
    INSERT = "INSERT"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
```

`Record` gains `operation: Operation | None = None`. Snapshot strategies
(FULL_LOAD/INCREMENTAL) leave it `None` and are unaffected. A CDC source sets it per
event. `record_key`/`content_hash` are still computed by the executor from PK /
non-PK values; DELETE events carry at least the PK, so `record_key` resolves
(`content_hash` is unused for deletes).

## Ordering without an LSN in the data path

A change stream is order-sensitive (insert→delete→insert of one PK must resolve to the
last event). The staging table carries a server-assigned ordering column
`_dr_seq BIGINT GENERATED ALWAYS AS IDENTITY`. Because the executor streams CDC records
in source/commit order and `write_staging` inserts them in that order, the identity
values reflect change order across all batches of a run — **no LSN or sequence field
on `Record` is needed.** `apply_changes` orders by `_dr_seq`. The LSN remains purely a
Spec 2 checkpoint concern, outside the data path.

## Staging vs final table shape

`prepare_staging_table` is updated so the two tables differ:

- **Staging:** data columns + `_dr_record_key`, `_dr_content_hash`, `_dr_extracted_at`,
  `_dr_operation text`, `_dr_seq BIGINT GENERATED ALWAYS AS IDENTITY`.
- **Final:** data columns + `_dr_record_key`, `_dr_content_hash`, `_dr_extracted_at`,
  `UNIQUE(_dr_record_key)`. No `_dr_operation` / `_dr_seq` (staging-only).

`write_staging` always writes `_dr_operation` (the value of `record.operation`, or
`NULL` for snapshot records) and never writes `_dr_seq` (identity auto-assigns).

The destination's data-column detection changes from the fixed `_META_COLUMNS` tuple
to **excluding any column whose name starts with `_dr_`**, so the new metadata columns
are never mistaken for data in either `merge_to_final` or `apply_changes`.

## `apply_changes` (new destination path)

New abstract method on `BaseDestination`:

```python
def apply_changes(self, staging_table, stream, primary_key_columns, delete_strategy) -> WriteResult
```

Postgres implementation:

1. Collapse to the last event per key:
   `SELECT DISTINCT ON (_dr_record_key) * FROM <staging> ORDER BY _dr_record_key, _dr_seq DESC`.
2. Apply deletes (only when `delete_strategy == HARD_DELETE`):
   `DELETE FROM <final> WHERE _dr_record_key IN (latest where _dr_operation = 'DELETE')`.
3. Upsert non-deletes:
   `INSERT INTO <final> (cols) SELECT cols FROM latest WHERE _dr_operation IS DISTINCT FROM 'DELETE'
    ON CONFLICT (_dr_record_key) DO UPDATE SET <data + _dr_content_hash + _dr_extracted_at = EXCLUDED...>`.
4. `WriteResult(records_written = upserted rowcount, records_skipped = 0, bytes_written = 0)`.

`delete_strategy` in the CDC path:
- `HARD_DELETE` → delete events remove the row.
- `IGNORE` → delete events are dropped (upserts only; existing rows untouched).
- `SOFT_DELETE` → `NotImplementedError` (unchanged stance).

`merge_to_final` is untouched beyond the `_dr_`-prefix data-column detection change.

## Executor branch

In `RunExecutor.execute`, after staging:

- `read_strategy == CDC` → `destination.apply_changes(staging_table, stream, pk, delete_strategy)`.
- otherwise → `destination.merge_to_final(...)` (unchanged).

The status flow (STAGED → MERGING → SUCCEEDED) is reused. For CDC in this spec, the
extract `state` is `None` and no checkpoint is persisted — LSN checkpointing is Spec 2.
`record_key`/`content_hash` are computed for every record as today.

## Validation

`validate_capabilities` gains a pipeline-consistency rule: if
`read_strategy == CDC` and `write_mode != MERGE`, raise `PipelineConfigError`
(→ `CONFIG_ERROR`). The CDC + `APPEND` event-log variant is deferred; rejecting it
explicitly avoids silently mishandling it. (`read_strategy == CDC` will also require
the source to declare CDC support; PostgresSource does not until Spec 2, so a CDC
pipeline cannot run end-to-end yet — expected.)

## Testing

- **Enum / Record:** `Operation` values; `Record.operation` defaults `None`.
- **Destination (testcontainers):**
  - `prepare_staging_table` creates staging with `_dr_operation` / `_dr_seq` and a final
    table without them.
  - `apply_changes` with `HARD_DELETE`: insert + update upsert rows; delete removes them.
  - Collapse by `_dr_seq`: for one key, insert-then-delete resolves to absent;
    delete-then-insert resolves to present.
  - `IGNORE`: delete events leave existing rows; `SOFT_DELETE` raises `NotImplementedError`.
- **Executor (SQLite, mock CDC source declaring `supported_strategies=[CDC]`):**
  CDC pipeline calls `apply_changes`, not `merge_to_final`; operation flows to staging.
- **Validation:** `CDC` + non-`MERGE` write_mode → `PipelineConfigError`.

## Files

- `engine/src/dataroute/enums.py` — `Operation` enum
- `engine/src/dataroute/records.py` — `Record.operation`
- `engine/src/dataroute/connectors/base.py` — `apply_changes` abstract method
- `engine/src/dataroute/connectors/destinations/postgres.py` — staging/final shapes,
  `_dr_`-prefix data-column detection, `write_staging` operation column, `apply_changes`
- `engine/src/dataroute/connectors/validation.py` — CDC ⇒ MERGE rule
- `engine/src/dataroute/worker/executor.py` — CDC branch to `apply_changes`
- `engine/tests/test_enums.py`, `engine/tests/test_records.py`,
  `engine/tests/connectors/test_postgres_destination.py`,
  `engine/tests/connectors/test_validation.py`,
  `engine/tests/worker/test_executor.py`

## Open / deferred (Spec 2 and beyond)

- Postgres logical-replication CDC source: replication slot, decoding plugin
  (`wal2json`/`pgoutput`, `test_decoding` for tests), op-tagged `Record` stream.
- LSN checkpointing and replication feedback; slot lifecycle and WAL-retention safety.
- CDC + `APPEND` immutable event-log output.
- `SOFT_DELETE`.
