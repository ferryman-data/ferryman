# SOFT_DELETE delete strategy

Implement `DeleteStrategy.SOFT_DELETE` for the Postgres destination: rows that disappear
from the source are marked in the final table rather than removed from it.

CDC is explicitly out of scope. `apply_changes` keeps its `NotImplementedError`, which the
matrix makes unreachable.

## Current state

`SOFT_DELETE` has existed as an enum member since the beginning but has never been
implemented:

| location | state |
|---|---|
| `enums.py:25` | `SOFT_DELETE` is a `DeleteStrategy` member |
| `postgres.py:176` | `supported_delete_strategies = [IGNORE, HARD_DELETE]` — not declared |
| `postgres.py:490, 558` | `raise NotImplementedError("SOFT_DELETE is not supported in v1")` |
| `catalog.py:19` | description is `"Not supported in v1."` |

The wizard already renders it as a disabled option card reading *"destination doesn't
support SOFT_DELETE"*, because `Wizard.tsx:64` gates each option on the destination's
declared capabilities. Nothing needs to be added to make the option appear — it appears
today, disabled.

## Why FULL_LOAD and MERGE only

**Read strategy must be `FULL_LOAD`.** Soft delete detects deletions the same way
`HARD_DELETE` does: a row present in the final table and absent from staging has been
deleted at the source. That inference is only valid when staging holds a complete snapshot.
Under `INCREMENTAL`, staging holds only rows that changed since the watermark, so every
unchanged row would be marked deleted — the same catastrophe `HARD_DELETE` is already
guarded against. `CDC` would be valid in principle (explicit delete events) but is out of
scope here.

**Write mode must be `MERGE`.**

- `REPLACE` truncates the final table and reloads the staged set. The truncate erases the
  soft-delete history, and nothing is ever absent-but-present, so the strategy silently
  becomes a no-op.
- `APPEND` uses `ON CONFLICT DO NOTHING`. A row that disappears and later returns would be
  skipped on re-insert, so its marker would never be cleared and it would stay flagged
  deleted while being live at the source.

`MERGE` is the only mode whose `DO UPDATE` can clear the marker, which the resurrection
rule below requires.

## The curated column

`_deleted_at timestamptz`, nullable. `NULL` means the row is live; a timestamp is the UTC
time DataRoute observed it missing from a snapshot.

A new `_CURATED_DELETED = "_deleted_at"` constant sits beside the existing
`_CURATED_TS = "_extracted_at"`. Like that column it is **not** `_dr_`-prefixed, because it
is exposed to downstream consumers — and consequently a source column of the same name is
rejected. The existing collision check at the top of `prepare_staging_table` extends to
cover both names.

Unlike `_extracted_at` it is **not** `NOT NULL DEFAULT now()`. NULL has to mean "live", so
the column is created plain-nullable on a fresh table and added nullable to a pre-existing
one — the same policy already used for added columns generally.

**The staging table is unchanged.** `_deleted_at` exists only on the final table. Deletion
is inferred from a row's *absence* from staging, so there is nothing for a source or a
staging row to carry. `_data_columns` reads the staging table and filters on the `_dr_`
prefix, so it never sees the column and the insert column list is unaffected — new rows
simply get NULL.

### Why it is added to every final table

`prepare_staging_table(staging_table, stream, schema, primary_key_columns)` does not receive
the delete strategy, and it is an `@abstractmethod`. Threading `delete_strategy` through it
would change the signature on `BaseDestination` and break every implementation and test
fake — the trap already hit when adding `drop_final_table`, which is why that method was
made non-abstract with a default instead.

Adding the column unconditionally avoids the contract change, matches how `_extracted_at`
is already always-on, costs one null-bitmap entry per row, and means switching a pipeline
to `SOFT_DELETE` requires no schema change. The cost is that tables belonging to `IGNORE`
and `HARD_DELETE` pipelines carry a column that is always NULL.

## Write path

In `merge_to_final`, the `NotImplementedError` guard is removed and two changes are made.

**Marking**, after the insert, alongside the existing `HARD_DELETE` branch:

```sql
UPDATE final f SET _deleted_at = now()
WHERE f._deleted_at IS NULL
  AND NOT EXISTS (SELECT 1 FROM staging s WHERE <pk match>)
```

The `_deleted_at IS NULL` predicate is what makes this idempotent. Without it, every
subsequent run would bump the timestamp of every already-deleted row, so the column would
report the time of the last run rather than the time of deletion.

**Resurrection.** `_deleted_at = NULL` joins the `DO UPDATE` SET list, but only when
`delete_strategy == SOFT_DELETE`. Gating it matters: an `IGNORE` pipeline writing to a table
that a previous configuration soft-deleted into must not silently clear those markers.

Because the strategy is restricted to `MERGE`, the `DO UPDATE` path always exists when
`SOFT_DELETE` is in play.

`HARD_DELETE` and `IGNORE` behaviour is unchanged.

## Matrix: a new constraint kind

`SOFT_DELETE` constrains both read strategy and write mode. The published constraints in
`catalog.py` today express three relations:

```
read_strategy_forces_write_mode
write_mode_requires_read_strategy
delete_strategy_requires_read_strategy
```

There is no delete-strategy-to-write-mode relation, so one is added:

```python
"delete_strategy_requires_write_mode": {"SOFT_DELETE": ["MERGE"]},
"delete_strategy_requires_read_strategy": {
    "HARD_DELETE": ["FULL_LOAD", "CDC"],
    "SOFT_DELETE": ["FULL_LOAD"],
},
```

`validation.py` gains the matching enforcement, and `PostgresDestination` adds `SOFT_DELETE`
to `supported_delete_strategies`. The catalog description changes from `"Not supported in
v1."` to a real one.

**The contract test must grow with this.** `test_published_matrix_matches_enforced_validation`
walks all combinations comparing the published predicate against `validate_capabilities`,
but its `_catalog_allows` helper only knows the three existing relations. Without teaching it
the fourth, it would keep passing while the wizard offered `SOFT_DELETE + APPEND` — precisely
the drift the test exists to catch. `matrix.ts` needs the same predicate for the same reason.

## Wizard

The new constraint is bidirectional, which the current auto-correct does not handle.
`Wizard.tsx` recomputes write mode and delete strategy when the read strategy or destination
changes; the flow is read → write and read → delete. A delete → write dependency is new:
selecting `SOFT_DELETE` while write mode is `APPEND` must move write mode to `MERGE`.

`writeReason` therefore also consults the delete strategy, and the auto-correct effect gains
`deleteStrategy` as a dependency. Both remain disable-with-reason; nothing is hidden.

## Testing

**Connector** (`tests/connectors/test_postgres_destination.py`, real Postgres):

- a row absent from staging gets `_deleted_at` set; rows present stay NULL
- re-running does not change an existing `_deleted_at` (idempotence — the guard above)
- a row that reappears has `_deleted_at` cleared back to NULL
- `_deleted_at` is added, nullable, to a pre-existing final table
- a source column named `_deleted_at` raises `PipelineConfigError`
- `IGNORE` and `HARD_DELETE` leave `_deleted_at` untouched, including a table that already
  has markers set

**Validation** (`tests/connectors/test_validation.py`, SQLite/pure):

- `SOFT_DELETE` + `FULL_LOAD` + `MERGE` passes
- `SOFT_DELETE` + `INCREMENTAL` raises
- `SOFT_DELETE` + `CDC` raises
- `SOFT_DELETE` + `REPLACE` raises
- `SOFT_DELETE` + `APPEND` raises

**Catalog contract** (`tests/api/test_catalog.py`): `_catalog_allows` learns
`delete_strategy_requires_write_mode`; the existing exhaustive sweep then covers the new
combinations automatically.

**Web** (`wizard/matrix.test.ts`): the write-mode predicate rejects `APPEND` when the delete
strategy is `SOFT_DELETE`, and `deleteStrategyDisabledReason` rejects `SOFT_DELETE` under
`INCREMENTAL`.

## Known caveats

- **Switching away from `SOFT_DELETE` strands markers.** Rows already marked stay marked;
  nothing clears them, and the schema policy never drops columns. Recovery is a manual
  `UPDATE ... SET _deleted_at = NULL`.
- **Downstream consumers must filter `WHERE _deleted_at IS NULL`.** Soft-deleted rows remain
  in the table by definition; a consumer that does not filter will see them. This is the
  inherent cost of the strategy, not a defect.
- **The final table grows without bound.** Nothing purges old soft-deleted rows. A retention
  or purge mechanism is a separate concern and is not in scope.

## Out of scope

- CDC support. `apply_changes` keeps its `NotImplementedError`; the matrix rule makes
  `SOFT_DELETE` + `CDC` a config error, so it is unreachable rather than merely untested.
- Purge/retention of soft-deleted rows.
- Any destination other than Postgres. `AzureSqlSource` is source-only and there is no
  second destination.
