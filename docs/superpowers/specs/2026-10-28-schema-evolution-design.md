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

1. **Convert in place** when no stored value changes: every value converts to the new type and
   back to itself (`(c::new)::old IS DISTINCT FROM c` finds none), then `ALTER COLUMN … TYPE
   <new> USING <col>::<new>`, in a savepoint. A cast that merely succeeds isn't enough: numeric
   to integer rounds 1.50 to 2, text `'007'` to integer is 7. Padding into `char(n)` from
   another type can't be seen by a round trip (converting back trims it), so it always keeps.
   The rows keep their values, converted; nothing needs reloading. The conversion runs with
   the session time zone set to UTC, so a `timestamp` that becomes `timestamptz` is read as UTC
   (the destination sets no zone of its own, so the server's default would otherwise decide).
2. **Otherwise keep the old column** under a new name, `<col>_before_<YYYYMMDD>` (cut to fit
   Postgres's 63 bytes, a numeric suffix if that is taken), and add `<col>` with the new type.
   Its stored values stay readable in the renamed column; `<col>` is NULL in every existing row.
3. **Refill** the new column with one full read of the source, whatever the read strategy: an
   `INCREMENTAL` pipeline reads from the beginning, a `CDC` pipeline takes a new snapshot. The
   merge then fills only that column, and only where it is NULL, for every key the read
   returned: `APPEND` still never rewrites a row's data, and the watermark and checkpoint
   advance as after any successful run.

**The refill is marked on the column itself**, as a comment set in the transaction that adds it
(`DataRoute: refilling …`); the kept column is marked too (`DataRoute: kept …`). Every run reads
the markers back, so the change and what is still owed for it commit together: a run that dies
anywhere after the DDL leaves the marker, and the next run refills. The merge that fills the
column clears its marker in its own transaction. Nothing has been read yet when a run finds a
marker, so that run reads in full itself (a restart from the beginning, without touching the
user's `restart_from`). A `CDC` change batch never clears a marker; only a snapshot has every
row.

An earlier draft put the refill in `restart_from`, committed before the DDL. That broke two
ways: `restart_from` is the user's restart, which the pipeline page lets anyone cancel (taking
the refill with it), and whether a column needs refilling is only known once the conversion has
been tried.

A rebuild is refused (`CONFIG_ERROR`, as under Stop) for a primary-key column (renaming it away
would leave the table without its key) and for a column a view reads (Postgres refuses to
retype it, and a rename would leave the view reading the frozen old values).

## Recording what changed: `schema_changes`

Every run records the changes it made to the destination, as `pipeline_runs.schema_changes`
(JSON, NULL when there were none): a list of `{column, change, from, to}`, `change` one of
`added`, `widened`, `converted`, `kept_as` (with `kept_as` the old column's new name), `no_longer_in_source`,
`not_null_set`, `not_null_dropped`.

- The run's detail (the Runs page's expanded row) lists them.
- The pipeline page shows the columns that are no longer in the source
  (`pipelines.columns_not_in_source`, kept by every run that prepares the destination), until
  the source has them again.
- `no_longer_in_source` is recorded on the run that first notices it, not on every run.
- No alert: a change that stops the pipeline already alerts as a configuration error, and one
  that doesn't needs no one woken.

## Destination contract

- `prepare_staging_table(..., type_change) -> SchemaChanges`: as before, plus steps 1 and 2,
  and returns the changes made (the list above), `refill` (the columns still marked
  refilling) and `not_in_source` (the table's columns the source no longer has, its own kept
  columns aside).
- `merge_to_final(..., refill)` and `apply_changes(..., refill)` fill those columns where NULL
  and clear their markers (`apply_changes` only on a full snapshot).

The executor passes the pipeline's `type_change`, switches the run to a full read when `refill`
is not empty, records the changes on the run, keeps `not_in_source` on the pipeline
(`columns_not_in_source`), and adds `no_longer_in_source` for a column that has just joined it.

Each destination implements the same policy with its own DDL, and keeps its markers with the
table: a column comment on Postgres, an extended property on SQL Server, the field's metadata on
Delta.

- **Postgres:** as above.
- **SQL Server / Azure SQL:** the same round trip, then `ALTER TABLE … ALTER COLUMN` to convert
  in place, and `sp_rename` to keep the old column. (How SQL Server fails a conversion part-way,
  and what its implicit conversions change, is to confirm in that destination's spec.)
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
| `db/models/pipeline.py`, migration 0028 | `pipelines.type_change` (default `STOP`), `pipelines.columns_not_in_source`, `pipeline_runs.schema_changes` |
| `connectors/base.py` | `SchemaChanges`; `prepare_staging_table(..., type_change)` returns it |
| `connectors/destinations/postgres.py` | convert, keep, refill, record |
| `worker/executor.py` | the full read when a column is marked; record `schema_changes` and `columns_not_in_source` |
| `api/schemas.py`, `api/pipelines.py`, `api/catalog.py` | the setting on create, update and validate; its descriptions |
| `web/` | the setting on the Behavior step and the edit form; schema changes in the run detail and on the pipeline page |
| `docs/site/` | `connectors.md` (what each destination does), `using.md` (the setting), `limits.md` |
| `engine/CLAUDE.md`, `docs/decisions/engine-data.md` | the schema mirroring rules |

## Upgrading

Migration 0028 adds the three columns; every existing pipeline is `STOP`, so nothing behaves
differently until someone chooses Rebuild.
