# Schema evolution

What a pipeline does when its source table's columns change, for every destination. Written
before the SQL Server and Delta destinations because both implement it: a policy settled now
is written once per destination, not twice.

## Current state

The Postgres destination reconciles the final table at the start of every run
(`PostgresDestination.prepare_staging_table` → `_reconcile_final`):

| Source change | Today |
|---|---|
| A column added | Added to the final table, nullable. |
| A column's type widened (`integer → bigint`, `varchar(20) → text`, `numeric` precision up, `real → double precision`, more fractional seconds) | The final column is altered to the wider type. |
| A column's type narrowed (`numeric(10,2) → numeric(8,2)`, `bigint → integer`) | Nothing: the final column is already wider and holds every new value. |
| A column's type changed incompatibly (`text → integer`, `integer → text`, `date → timestamp`, `timestamp → timestamptz`, any array change) | `PipelineConfigError`: the run ends `CONFIG_ERROR`, every later run too, until someone fixes the final table by hand. The message names the table, column and both types. |
| A column dropped | Kept in the final table; its `NOT NULL` is dropped so inserts don't fail; new rows get NULL. |
| `NOT NULL` changed | Mirrored onto columns present in both, except the key; refused (`CONFIG_ERROR`) when the final table already holds NULLs there. |

Nothing records that any of this happened: the only trace is the final table itself.

## Decisions taken (2026-10-28)

- **A per-pipeline policy for incompatible type changes:** *Stop* (today's behavior, the
  default) or *Rebuild*.
- **A dropped column is kept**, NULL from then on, as today, and shown as no longer in the
  source.

## The policy: `type_change`

A new pipeline setting, `type_change`, with two values (`enums.TypeChangePolicy`):

- `STOP` (default): today's `CONFIG_ERROR`, with a message that says what to do: change the
  destination column by hand, or switch the pipeline to Rebuild.
- `REBUILD`: DataRoute changes the destination column itself, without losing a stored value
  (below).

It is a behavior setting: chosen on the wizard's Behavior step, under delete handling, and
editable afterwards like the write mode (`pipelines:update`, refused while a run is in
progress). It applies to incompatible changes only; added and widened columns evolve under
both values, as today.

## Rebuild: no stored value is lost

A reload alone can't rebuild a column: `APPEND` never rewrites an existing row, `INCREMENTAL`
reads only the rows that changed, and rows the source deleted (kept under `IGNORE`, marked under
`SOFT_DELETE`) are never read again. Retyping a column to NULL and reloading would erase its
value in all of those rows for good. So, for each incompatibly changed column:

1. **Convert in place** when every stored value converts: `ALTER COLUMN … TYPE <new> USING
   <col>::<new>`, all or nothing in one transaction. This covers the common changes (integer
   to text, numeric text to integer, date to timestamp). The rows keep their values, converted;
   nothing needs reloading.
   The conversion runs with the session time zone set to UTC, so a `timestamp` that becomes
   `timestamptz` is read as UTC rather than the server's zone. (To confirm while implementing:
   that the Postgres destination's writes are UTC today.)
2. **Otherwise keep the old column** under a new name, `<col>_before_<YYYYMMDD>` (a numeric
   suffix if that is taken), and add `<col>` with the new type. Its stored values stay readable
   in the renamed column; `<col>` is NULL in every existing row.
3. **Refill** the new column with one full read of the source, whatever the read strategy: an
   `INCREMENTAL` pipeline reads from the beginning, a `CDC` pipeline takes a new snapshot. The
   merge then fills only that column, and only where it is NULL, for every key the read
   returned: `APPEND` still never rewrites a row's data, and the watermark and checkpoint
   advance as after any successful run.

The refill rides on the existing restart machinery: `Pipeline.restart_from = {"from":
"beginning", "refill": [<columns>]}`, committed to the control plane **before** the destination
is altered. The order matters: a run that dies after the DDL would leave the next run comparing
a column that already has its new type, finding no change, and never filling it. With the
restart committed first, every later run reads in full and fills those columns until one
succeeds, which clears it (as any restart is cleared today). Nothing has been read yet when the
change is found, so the run that finds it does the full read itself; no extra run is queued.

A rebuild is refused (`CONFIG_ERROR`, as under Stop) for a primary-key column: renaming a key
column away would leave the table without its key.

## Recording what changed: `schema_changes`

Every run records the changes it made to the destination, as `pipeline_runs.schema_changes`
(JSON, NULL when there were none): a list of `{column, change, from, to}`, `change` one of
`added`, `widened`, `converted`, `kept_as` (with `to` the new name), `no_longer_in_source`,
`not_null_set`, `not_null_dropped`.

- The run's detail (the Runs page's expanded row) lists them.
- The pipeline page shows the columns that are no longer in the source, from the latest run
  that recorded them, until the source has them again.
- `no_longer_in_source` is recorded on the run that first notices it, not on every run.
- No alert: a change that stops the pipeline already alerts as a configuration error, and one
  that doesn't needs no one woken.

## Destination contract

Two steps, so the refill can be committed between them:

- `schema_changes(stream, current_schema, primary_key_columns, type_change) -> SchemaChanges`,
  new and read-only: what preparing would change (the list above) and `refill: list[str]`
  (the columns step 3 must fill). Under `STOP` an incompatible change raises here, before
  anything is altered.
- `prepare_staging_table(..., type_change)` applies it, as today plus steps 1 and 2.
- `merge_to_final` and `apply_changes` take `refill: list[str]`, the columns to fill where NULL.

The executor calls `schema_changes`; when `refill` is not empty it commits the restart (adding
to any refill already pending) and rebuilds the run's read state as a full read; then it calls
`prepare_staging_table`, extracts, and merges with the refill list from `restart_from`. It
records the list on the run with its other counts.

Each destination implements the same policy with its own DDL:

- **Postgres:** as above.
- **SQL Server / Azure SQL:** `ALTER TABLE … ALTER COLUMN` converts in place (it fails the
  statement, not part of the table, when a value doesn't convert); `sp_rename` keeps the old
  column.
- **Delta:** converting a column's type means rewriting the table's files, and renaming one
  needs column mapping (`delta.columnMapping.mode = name`). DataRoute creates its Delta tables
  with column mapping on, so step 2 is a metadata change; step 1 is a rewrite of the table and
  is skipped (straight to step 2). Settled in the Delta destination's own spec.

## Out of scope

- Renamed source columns: a rename looks like one column dropped and one added, and is
  handled as exactly that. Detecting renames would need guessing.
- Dropping destination columns, in any mode.
- Mirroring defaults, CHECKs or indexes other than the key's.
- Changing a primary key's type under Rebuild (above).

## Changes

| Area | Change |
|---|---|
| `enums.py` | `TypeChangePolicy` (`STOP`, `REBUILD`) |
| `db/models/pipeline.py`, migration 0028 | `pipelines.type_change` (default `STOP`), `pipeline_runs.schema_changes` |
| `connectors/base.py` | `SchemaChanges`; `prepare_staging_table(..., type_change)` returns it |
| `connectors/destinations/postgres.py` | convert, keep, refill, record |
| `worker/executor.py` | record `schema_changes`; commit the refill restart before the DDL |
| `api/schemas.py`, `api/pipelines.py`, `api/catalog.py` | the setting on create, update and validate; its descriptions |
| `web/` | the setting on the Behavior step and the edit form; schema changes in the run detail and on the pipeline page |
| `docs/site/` | `connectors.md` (what each destination does), `using.md` (the setting), `limits.md` |
| `engine/CLAUDE.md`, `docs/decisions/engine-data.md` | the schema mirroring rules |

## Upgrading

Migration 0028 adds both columns; every existing pipeline is `STOP`, so nothing behaves
differently until someone chooses Rebuild.
