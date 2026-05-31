# Destination Table Management — Design Spec

**Date:** 2026-05-31
**Status:** Approved (pending implementation plan)

Covers connector review items #1 (write to existing tables), #2 (schema evolution),
#3 (type fidelity) as one coherent change: make `PostgresDestination`'s table
management real instead of "only works on tables it created with `_dr_` columns."

## Locked decisions

1. **Upsert on the business primary key** (`primary_key_columns`), not the synthetic
   `_dr_record_key`. The final table holds **only business columns** + a unique
   constraint on the PK. No `_dr_` columns in the final table. (This revises the
   earlier `_dr_record_key`-in-final design; CLAUDE.md will be updated.)
2. **Schema mirroring, add + safe-widen, never narrow/drop.** New source columns are
   added; compatible type widenings are applied automatically; incompatible/narrowing
   changes raise a terminal error for manual intervention; downstream columns are never
   dropped.
3. **Type fidelity via `format_type`.** `discover()` returns full DDL types (length,
   precision, arrays preserved). Non-built-in types (enum/domain/composite/custom) that
   don't exist in the target are represented as `text` at creation (lossless for their
   textual values) — this is creation-time representation, *not* the rejected
   widen-to-text-on-change safety net.

## Scope

- **In:** PK-based upsert; writing to pre-existing target tables (no `_dr_` columns
  required); per-run schema reconciliation (add columns, widen compatible types);
  `format_type`-based discovery; this applies to FULL_LOAD/INCREMENTAL (`merge_to_final`)
  and CDC (`apply_changes`).
- **Out:** dropping downstream columns when the source drops one (left in place, NULL
  for new rows); automatic handling of incompatible/narrowing type changes (→ hard
  error); multi-database type translation (Postgres→Postgres only); SOFT_DELETE.

## `discover()` change (type fidelity)

Replace the `information_schema.data_type` query with `pg_catalog` +
`format_type(a.atttypid, a.atttypmod)`, which yields DDL-ready types:
`integer`, `character varying(255)`, `numeric(10,2)`, `timestamp with time zone`,
`jsonb`, `text[]`, etc. `SourceSchema.columns` stays `dict[str, str]` (name → DDL type).

## Final-table model

`<final>` = the business columns (types from the source schema, see type mapping) +
a **unique constraint on `primary_key_columns`**. No `_dr_record_key` /
`_dr_content_hash` / `_dr_operation` / `_dr_seq` in the final table.

**Staging is unchanged** — it keeps `_dr_record_key`, `_dr_content_hash`,
`_dr_extracted_at`, `_dr_operation`, identity `_dr_seq` (the executor's hashing and CDC
ordering still use them; `_dr_record_key` remains the CDC collapse key inside staging).

## `prepare_staging_table` — reconciliation algorithm

Per run, after (re)creating staging:

1. **Final absent:** `CREATE TABLE <final> (<business cols>, PRIMARY KEY (pk_cols))`.
2. **Final present:**
   - Ensure a unique index/constraint exists on `pk_cols`; create one if missing.
     If creation fails because existing data has duplicate keys → `PipelineConfigError`
     (the table can't support PK upsert).
   - For each source column **absent** downstream → `ALTER TABLE ADD COLUMN` (nullable).
   - For each source column **present** downstream with a **different type** → compare
     via the widening matrix below; widen with `ALTER COLUMN TYPE`, else raise
     `PipelineConfigError`.
   - Downstream columns **not in the source** are left untouched (never dropped).

Both branches work on tables DataRoute did not create, as long as a PK/unique on
`pk_cols` exists or can be created.

### Type widening matrix (current downstream type → desired source type)

Auto-widen (`ALTER COLUMN TYPE`), comparing normalized `format_type` strings:

- Identical → no-op.
- `smallint` → `integer` → `bigint` → `numeric`.
- `numeric(p,s)` → `numeric(p2,s2)` where `p2 ≥ p` and `s2 ≥ s`; any `numeric(...)` →
  unconstrained `numeric`.
- `character(n)` / `character varying(n)` → same with larger length, or → `text`.
- `real` → `double precision`.

Anything else — any narrowing, scale/precision decrease, or cross-family change
(`timestamp`↔`date`, `text`→`integer`, etc.) — is **incompatible** →
`PipelineConfigError` → run ends `CONFIG_ERROR` (terminal, non-retryable). The operator
resolves it (e.g. manually alters the target); the next scheduled run re-reconciles and
proceeds.

## Type mapping (creation / add-column)

Built-in scalar and array types (and the widening targets above) are emitted verbatim
from `format_type`. A column whose type is not a recognized built-in (enum/domain/
composite/custom) is created as `text`. This replaces the lossy fixed `_TYPE_MAP`.

## `merge_to_final` (snapshot) — PK-keyed

- `col_list` = business columns (no `_dr_`). Build PK conflict target from `pk_cols`.
- `APPEND` → `INSERT INTO <final> (cols) SELECT cols FROM <staging>`.
- `REPLACE` → `TRUNCATE <final>` then insert (FULL_LOAD only, already validated).
- `MERGE` → `INSERT ... SELECT ... FROM <staging> ON CONFLICT (pk_cols) DO UPDATE SET
  <non-pk cols> = EXCLUDED...`. **No content-hash skip-unchanged** (the final table no
  longer stores `_dr_content_hash`); conflicts always update. `records_written` =
  `cursor.rowcount`, `records_skipped` = 0.
- `HARD_DELETE` (FULL_LOAD) → delete rows whose PK tuple is absent from staging:
  `DELETE FROM <final> WHERE (pk_cols) NOT IN (SELECT pk_cols FROM <staging>)`.

## `apply_changes` (CDC) — PK-keyed

- Collapse to last event per key in staging (`DISTINCT ON (_dr_record_key)
  ORDER BY _dr_record_key, _dr_seq DESC` — staging still has `_dr_record_key`).
- `HARD_DELETE` → delete `<final>` rows whose PK tuple matches a collapsed row with
  `_dr_operation = 'DELETE'`.
- Upsert non-delete collapsed rows: `INSERT ... (business cols) ... ON CONFLICT
  (pk_cols) DO UPDATE SET <non-pk cols> = EXCLUDED...`.
- `IGNORE` unchanged (collapse over non-deletes, upsert only).

## Validation

`validate_capabilities` additionally requires `primary_key_columns` to be non-empty for
`MERGE` and `CDC` (PK upsert needs a key). Existing matrix rules (REPLACE→FULL_LOAD,
HARD_DELETE→FULL_LOAD/CDC, CDC→MERGE) stand.

## Error handling

- Incompatible/narrowing type change, or un-creatable PK unique index → `PipelineConfigError`
  → `CONFIG_ERROR` (terminal; manual intervention; auto-resumes once fixed).
- `ALTER COLUMN TYPE` is a full table rewrite under `ACCESS EXCLUSIVE` — documented
  operational cost of a widening on a large target.

## Testing (testcontainers)

- `discover()` returns precise types (`character varying(255)`, `numeric(10,2)`, arrays).
- Write to a **pre-existing** table with no `_dr_` columns: MERGE upserts on the PK.
- Schema evolution: source adds a column → final gets it (existing rows NULL); source
  widens `int`→`bigint` / `varchar(10)`→`varchar(50)` → final column widened, run
  succeeds; incompatible change (`text`→`integer`) → `CONFIG_ERROR`; dropped source
  column → final column retained.
- MERGE upsert + HARD_DELETE + CDC `apply_changes` all keyed on a composite PK
  (two-column PK case).
- Custom/enum source type → final column created as `text`.
- Existing e2e/connector tests updated for the no-`_dr_`-in-final model.

## Files

- `engine/src/dataroute/connectors/sources/postgres.py` — `discover` via `format_type`
- `engine/src/dataroute/connectors/destinations/postgres.py` — final-table model,
  reconciliation (add/widen/error), widening matrix, type mapping, PK-keyed
  `merge_to_final` / `apply_changes`
- `engine/src/dataroute/connectors/validation.py` — require non-empty PK for MERGE/CDC
- `engine/tests/connectors/test_postgres_*.py` — existing-table, schema-evolution,
  composite-PK, type-fidelity tests; update e2e/destination tests for the new model
- `CLAUDE.md` — revise connector conventions (PK upsert, no `_dr_` in final, mirroring)

## Open / deferred

- Drop-column propagation; incompatible change auto-handling; multi-DB type translation.
- Concurrent `ALTER`/online schema change (avoiding the ACCESS EXCLUSIVE lock).
- Re-introducing content-hash skip-unchanged (would need a managed metadata side-table
  to avoid touching the target's columns).
