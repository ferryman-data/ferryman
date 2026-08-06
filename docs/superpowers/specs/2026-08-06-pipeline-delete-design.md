# Pipeline delete

Delete a pipeline from the UI, with an opt-in to also drop the destination table.

## Motivation

There is no way to remove a pipeline from the SPA. The API has a `DELETE /pipelines/{id}`
endpoint, but it is broken: `pipeline_runs.pipeline_id` is a `NO ACTION` foreign key and
nothing deletes the child rows, so the delete fails for any pipeline that has ever run.

Verified against the live database:

```
SELECT conname, confdeltype FROM pg_constraint
  WHERE conrelid='pipeline_runs'::regclass AND contype='f';
 pipeline_runs_pipeline_id_fkey | a

DELETE FROM pipelines WHERE id = (SELECT pipeline_id FROM pipeline_runs LIMIT 1);
ERROR:  update or delete on table "pipelines" violates foreign key constraint
        "pipeline_runs_pipeline_id_fkey" on table "pipeline_runs"
```

The existing test (`tests/api/test_pipelines.py:test_delete_pipeline`) deletes a pipeline
with zero runs, which is why the defect went unnoticed.

Deleting a pipeline also strands three external artifacts: the staging table, the CDC
replication slot, and — if the user wants it gone — the destination table.

## Why the destination table needs guarding

Two properties of the system make an unguarded `DROP TABLE` unsafe:

- DataRoute is designed to write into **pre-existing** destination tables. A final table
  may predate the pipeline and outlive it.
- **Nothing records whether DataRoute created a given final table.** There is no ownership
  flag on the table or in the control plane.
- The final table is derived from `stream` plus the destination config, so two pipelines
  sharing a stream and a destination resolve to the **same** table.

The design therefore treats the drop as opt-in, blocks the case it can detect
structurally (a shared table), and requires a typed confirmation for the case it cannot
(a pre-existing table).

## API

```
DELETE /pipelines/{id}?drop_destination_table=true|false
```

Default `false`. A query parameter rather than a request body: DELETE bodies are
inconsistently supported and this is a single flag.

`svc.delete_pipeline(session, tenant_id, pipeline_id, drop_destination_table)` executes in
this order. Ordering is load-bearing — the irreversible external work happens before the
control-plane rows are removed, so a failure leaves the pipeline intact and traceable.

1. **Load and authorize.** Missing pipeline, or one belonging to another tenant → 404
   `"Pipeline not found"`.

2. **Active-run guard.** Any run for this pipeline whose status is in
   `ACTIVE_RUN_STATUSES` → 409 `"Pipeline has a run in progress"`. A worker mid-merge must
   never have its destination dropped underneath it. This mirrors the existing guards on
   `trigger_run` and `set_status`.

3. **Shared-table guard** (only when `drop_destination_table` is true). Any *other*
   pipeline in the same tenant with the same `destination_config_id` **and** the same
   `stream` → 409 naming the conflicting pipelines. The caller must delete or repoint them
   first.

   This check is tenant-scoped, because tenant isolation makes other tenants' pipelines
   invisible. A pipeline in a *different* tenant whose connection happens to point at the
   same physical database, schema and table would not be detected. The typed confirmation
   is the only guard for that case.

4. **Drop the destination table** (only when `drop_destination_table` is true). Resolve the
   destination connector config through the secret resolver, `connect()`, then
   `drop_final_table(stream)`. **Any failure aborts the whole operation**: nothing is
   deleted and the error surfaces to the caller. The pipeline record is the only thing that
   knows which table needed cleaning up, so it must not be discarded while the table
   survives.

5. **Delete the control-plane rows**, in one transaction:
   `run_claims` for this pipeline's runs → `pipeline_runs` → the pipeline.

6. **Best-effort cleanup, after the commit.** Drop the staging table
   (`_dr_staging_<hex>`). For a CDC pipeline, connect the source and call the existing
   `cleanup_stale_slots(<hexes of the tenant's remaining CDC pipelines>)`. Failures here
   are reported in the response, not raised.

### Why step 6 is best-effort while step 4 is fatal

Abort-on-failure is scoped to the destination table, not to DataRoute-owned artifacts.
Making step 6 fatal would render a pipeline permanently undeletable whenever its
destination is unreachable — even with the toggle off, where the user is only asking to
remove a control-plane record. The artifacts also largely self-heal: the executor calls both
`cleanup_stale_staging_tables` and `cleanup_stale_slots` on every run
(`worker/executor.py:94-95`), so any pipeline running against the same destination or
source reclaims what this delete missed.

The residual risk is a stranded replication slot when the deleted pipeline was the last CDC
pipeline on its source database. That case already exists and is documented in CLAUDE.md;
this design narrows it but does not close it.

### Response

204 on success when nothing was left behind. When step 6 reports a failure, 200 with:

```json
{ "warnings": ["Staging table _dr_staging_<hex> could not be dropped: <reason>"] }
```

The SPA surfaces warnings as an error-styled toast; the pipeline is gone either way.

## Connector contract

Two new methods on `BaseDestination`, **non-abstract**, defaulting to
`raise NotImplementedError`:

```python
def drop_final_table(self, stream: str) -> None
def drop_staging_table(self, staging_table: str) -> None
```

Non-abstract for the same reason `BaseSource.has_unique_key` and `cleanup_stale_slots`
are: adding an `@abstractmethod` would break every existing destination implementation and
every test fake. A destructive operation defaults to refusing rather than silently
succeeding.

`PostgresDestination` implements both as `DROP TABLE IF EXISTS` with `sql.Identifier`
quoting, committing on its own connection. `drop_final_table` splits `stream` through the
existing `_split_stream`, so schema qualification matches what `prepare_staging_table`
created.

**No new source method.** Slot cleanup reuses `cleanup_stale_slots` unchanged.

## Fixing the foreign key

Children are deleted **explicitly in the service**, not via `ON DELETE CASCADE`.

SQLite does not enforce foreign keys without `PRAGMA foreign_keys=ON`, which the test
fixtures do not set. A database-level cascade would therefore be completely unexercised by
the control-plane tests — they would pass whether or not the constraint were correct — and
it would require a migration. Explicit deletes behave identically on both dialects and are
directly testable on SQLite.

## Frontend

### `components/ConfirmDialog.tsx`

The application's first modal. Generic, because it replaces every confirmation in the app:

| Prop | Purpose |
|---|---|
| `title`, `body` | Heading and description |
| `confirmLabel` | Defaults to `Delete` |
| `danger` | Red confirm button |
| `requireTyped` | When set, an input must match this string before confirm enables |
| `children` | Extra controls rendered inside the body (the destination toggle) |
| `error` | Server error rendered inside the modal |
| `onConfirm`, `onCancel` | Callbacks; confirm may be async and shows a busy state |

Behavior: `role="dialog"` with `aria-modal`, focus moves to the dialog on open and returns
to the trigger on close, focus is trapped while open, Escape and backdrop click cancel.

`window.confirm` is removed from `Connections` and `AdminUsers` in the same change, so the
app ends with exactly one confirmation pattern. Shipping the modal alongside two
`window.confirm` call sites would mean two visually different confirmations for the same
class of destructive action.

### Pipeline delete modal

- Title `Delete pipeline`, body naming the pipeline and stating that run history goes too.
- A `.toggle-field` switch, **"Also drop the destination table"**, showing the stream it
  would drop. Default off.
- With the toggle on: a warning line, and a type-the-pipeline-name input gating the confirm
  button.
- 409s render inside the modal so the user can correct and retry without reopening it.

### `components/PipelineActions.tsx`

Gains a danger trash icon, so delete appears on both the pipelines list and the detail
page. A new optional `onDeleted` callback distinguishes the two: the list reloads, the
detail page navigates to `/pipelines`.

## Testing

**API** (`tests/api/test_pipelines.py`, SQLite):

- delete a pipeline **with runs** succeeds and removes its runs and run_claims — the
  regression test for the FK defect
- active run in each of `ACTIVE_RUN_STATUSES` → 409, pipeline survives
- terminal-status runs do not block deletion
- toggle on with a second pipeline sharing destination + stream → 409 naming it
- a pipeline sharing a destination but not a stream does **not** block
- toggle off → `drop_final_table` never called
- toggle on → `drop_final_table` called once with the stream
- `drop_final_table` raising → nothing deleted, pipeline still fetchable
- staging-drop failure → pipeline deleted, warning returned
- other tenant → 404

**Connector** (`tests/connectors/test_postgres_destination.py`, real Postgres):

- `drop_final_table` removes the table; is idempotent when it does not exist
- `drop_staging_table` likewise
- a table whose name needs quoting is dropped correctly

**Web** (vitest):

- `ConfirmDialog`: confirm disabled until the typed value matches; Escape and backdrop
  cancel; `onConfirm` fires once
- `PipelineActions`: delete opens the modal; confirming calls the API with
  `drop_destination_table` reflecting the toggle; a 409 renders in the modal

## Out of scope

- Table-ownership tracking (recording whether DataRoute created a final table). It would
  make the drop safe by construction rather than by confirmation, but needs a migration and
  a change to `prepare_staging_table`, and every table existing today would be
  unknown-ownership. Worth revisiting as its own slice.
- Cooperative run cancellation. Deletion blocks on an active run precisely because a worker
  cannot currently be asked to stop.
- Bulk delete.
