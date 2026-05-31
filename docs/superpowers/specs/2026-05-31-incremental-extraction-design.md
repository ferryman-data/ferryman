# Incremental Extraction — Design Spec

**Date:** 2026-05-31
**Status:** Approved (pending implementation plan)

## Goal

Add `INCREMENTAL` read strategy: a pipeline extracts only rows whose cursor column
has advanced past the previous run's high-water mark, instead of re-reading the whole
table every run. Read strategy (source side) and write mode (destination side) stay
independent per-pipeline axes — adding incremental does not change FULL_LOAD pipelines.

## Scope

- **In:** `INCREMENTAL` extraction driven by a single cursor column; checkpoint
  persistence and resume; per-pipeline boundary semantics derived from `write_mode`;
  Postgres source support; executor orchestration of state.
- **Out:** CDC and change-tracking strategies; multi-column cursors; cross-strategy
  capability validation beyond the minimal cursor-column check below; secret
  resolution.

## Configuration

Read-strategy parameters live in a new nullable JSON column on `Pipeline`,
symmetric with the existing `schedule_config`:

```
read_config: dict | None   # e.g. {"cursor_column": "updated_at"}
```

- Model: add `read_config` to `engine/src/dataroute/db/models/pipeline.py`
  (`Mapped[dict | None] = mapped_column(sa.JSON, nullable=True)`).
- Migration: new `0002_add_pipeline_read_config.py` adds the column (dialect-agnostic
  `sa.JSON`, nullable, no server default). SQLite test fixtures get it automatically
  via `Base.metadata.create_all`.
- `read_strategy` (`FULL_LOAD` / `INCREMENTAL`) already exists on `Pipeline` and in
  the `ReadStrategy` enum — no enum change.

For `INCREMENTAL`, `read_config["cursor_column"]` is required. The executor raises a
clear error (→ run `FAILED`) if it is missing.

## Boundary semantics (derived, not configured)

The executor computes the boundary operator per pipeline from `write_mode`:

| write_mode        | operator | rationale                                              |
|-------------------|----------|--------------------------------------------------------|
| `MERGE` / `REPLACE` | `>=`   | idempotent upsert on `_dr_record_key`; re-processing the boundary value is free and prevents silent loss of late-committed rows sharing that value |
| `APPEND`          | `>`      | avoids duplicate events; boundary-miss is the accepted append-only cost |

Neither connector hardcodes this; the executor owns it because it sees both the
source's `read_config` and the destination's `write_mode`.

## Separation of concerns

**Source** stays generic. `extract(stream, state)` receives:

```
state = None                                  # FULL_LOAD, or first incremental run
state = {                                     # incremental resume
    "cursor_column": "updated_at",
    "cursor_value": <last high-water mark>,   # JSON-serialized (str for datetime)
    "inclusive": True | False,
}
```

The source adds a `WHERE <cursor_column> >|>= %s` clause when `cursor_value` is not
`None`; otherwise it extracts the full table (first run establishes the baseline).
The source does not read or write checkpoints.

**Executor** orchestrates checkpoint state, connector-agnostically:

1. **Load** the prior high-water mark: the most recent prior `PipelineRun` for this
   pipeline whose `checkpoint_data` is non-null (ordered `queued_at` desc), taking
   `checkpoint_data["cursor_value"]`. Absent → first run, `cursor_value = None`.
2. **Build** `state` from `read_config["cursor_column"]`, that value, and
   `inclusive = write_mode != APPEND`. For `FULL_LOAD`, `state = None`.
3. **Track** the new high-water mark while streaming records:
   `max_cursor = max(record.data[cursor_column])` over the run (ignoring `None`).
4. **Persist** on success: set the current run's `checkpoint_data =
   {"cursor_column": ..., "cursor_value": serialize(max_cursor)}`. If the run
   extracted no rows, carry the previous `cursor_value` forward so the watermark
   never resets. Written in the same commit as `status = SUCCEEDED`.

`checkpoint_data` is only written on success, so a failed run never advances the
watermark; the retry resumes from the last successful checkpoint.

### Cursor serialization

`checkpoint_data` is JSON. The high-water mark is serialized for storage:
`datetime → .isoformat()`, other JSON-native types stored as-is. On the next run the
stored value is passed straight to the source as a query parameter; Postgres casts the
text to the column type in the comparison, so no deserialization is needed.

## PostgresSource changes

- `supported_strategies = [ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL]`.
- `extract` composes an optional `WHERE` clause with `psycopg2.sql` (operator chosen
  from `state["inclusive"]`, value passed as a bound parameter), still streaming
  through the named server-side cursor.

No `PostgresDestination` change — the staging→MERGE/APPEND path already handles the
load side; incremental only changes which rows arrive in staging.

## Error handling

- Missing `cursor_column` for an `INCREMENTAL` pipeline → executor raises → run
  `FAILED` with a clear message (existing try/except path).
- A cursor value that is `None` in a row is ignored for the high-water mark.
- Checkpoint write happens in the success commit; any failure leaves the prior
  watermark intact.

## Testing (real Postgres via testcontainers, plus SQLite executor units)

- **Source (testcontainers):** `extract` with an inclusive filter returns rows
  `>= value`; exclusive returns `> value`; no `cursor_value` returns all rows.
- **Executor (SQLite, mock connectors):**
  - First incremental run passes `cursor_value=None`, then writes `checkpoint_data`
    with the max cursor after success.
  - Second run loads the prior checkpoint and passes it into `extract`.
  - `inclusive` is `True` for `MERGE`, `False` for `APPEND`.
  - A run that extracts zero rows carries the previous watermark forward.
  - A failed run does not write `checkpoint_data`.
  - Missing `cursor_column` → run `FAILED`.
- **End-to-end (testcontainers):** two-run incremental MERGE — first run loads all
  rows and records the watermark; insert a newer row; second run loads only the new
  row (plus the boundary row under `>=`, collapsed by MERGE) and the final table is
  correct.

## Files

- `engine/src/dataroute/db/models/pipeline.py` — add `read_config`
- `engine/alembic/versions/0002_add_pipeline_read_config.py` — new migration
- `engine/src/dataroute/worker/executor.py` — state building, watermark tracking,
  checkpoint persistence, cursor serialization helper
- `engine/src/dataroute/connectors/sources/postgres.py` — incremental `WHERE`,
  `supported_strategies`
- `engine/tests/connectors/test_postgres_source.py` — incremental extract cases
- `engine/tests/worker/test_executor.py` — checkpoint/state unit tests
- `engine/tests/connectors/test_postgres_e2e.py` — incremental two-run e2e

## Open / deferred

- CDC / change-tracking strategies (`state` + log/snapshot mechanics).
- Multi-column or composite cursors.
- Full capability validation (pipeline `read_strategy` ∈ source
  `supported_strategies`, `write_mode` ∈ destination `supported_write_modes`) as a
  pre-flight check — worth a dedicated pass; only the cursor-column check is in scope
  here.
