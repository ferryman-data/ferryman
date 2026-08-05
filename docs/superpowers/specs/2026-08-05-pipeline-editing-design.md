# Pipeline Editing — Design

2026-08-05. Validated conversationally. Adds a `PATCH /pipelines/{id}` endpoint and an edit
form reachable from the pipeline detail page, including schedule configuration.

## Goal

A pipeline's configuration is immutable after creation — the only way to change a write
mode, fix a cursor column, or adjust an interval is to delete and recreate it (losing run
history). This adds editing for the fields that are safe to change between runs.

## User-validated decisions

1. **Behaviour and schedule are editable; the route is not.** Editable: `name`,
   `description`, `schedule_type`, `schedule_config`, `read_strategy`, `read_config`
   (cursor column), `write_mode`, `delete_strategy`, `primary_key_columns`. Locked:
   `source_connection_id`, `destination_connection_id`, `stream`.

   The route is locked because the destination table name is derived from the source
   table: changing either silently retargets writes to a different table and abandons the
   existing one — the same run history and name, but effectively a different pipeline.
   `status` is excluded too; pause/resume already own it.

2. **Behavioural edits are blocked during an active run** (409); name, description and
   schedule stay editable. The executor has already read the config for an in-flight run,
   so a mid-run behavioural change is invisible until the next run.

## The cursor-column hazard (engine fix, in scope)

`executor.py::_load_cursor_value` reads `checkpoint.get("cursor_value")` and **ignores the
`cursor_column` stored beside it**. Nothing can change the cursor column today, so this is
dormant. Once editing exists it becomes reachable and causes silent data loss: switching
the cursor from `updated_at` (watermark 2026-08-01) to `created_at` makes the next run
query `created_at >= 2026-08-01`, permanently skipping every older row, because the
watermark only advances.

**Fix:** `_load_cursor_value` returns `None` when the checkpoint's `cursor_column` differs
from the configured one, restarting the watermark. Re-reading rows is harmless — everything
dedups on the primary key — whereas skipping them is not.

## API

### `PATCH /pipelines/{pipeline_id}` → 200 `PipelineOut`

Route in `api/routes/pipelines.py`; service `api/pipelines.py::update_pipeline`.

`PipelineUpdate` (Pydantic) has every field optional. The service uses
`model_dump(exclude_unset=True)` so "not sent" is distinct from "explicitly null", making
partial updates work. Locked fields are absent from the schema.

Order of operations:

1. Load the row; 404 `"Pipeline not found"` when missing or cross-tenant.
2. Merge the patch onto the current values.
3. **Active-run guard:** if any of `read_strategy`, `read_config`, `write_mode`,
   `delete_strategy`, `primary_key_columns` differs from its current value *and* a run for
   this pipeline is in `ACTIVE_RUN_STATUSES` → 409 `"Cannot change pipeline behaviour while
   a run is in progress"`. Comparing merged-vs-current means a no-op PATCH during a run is
   not rejected, and name/description/schedule never trip the guard.
4. Validate the merged config exactly as create does: `_enums` (400 on an invalid value),
   then `validate_capabilities` against the pipeline's existing source/destination
   connectors (400 on a matrix violation, same message create gives). `validate_capabilities`
   already enforces a non-empty primary key.
5. INCREMENTAL requires `read_config.cursor_column` → 400 when absent.
6. Assign, commit. `IntegrityError` → 409 `"A pipeline with this name already exists"`,
   matching create.

## Web

- **Route** `/pipelines/:id/edit`, mirroring the existing `/connections/:id/edit` pattern,
  registered in `App.tsx`.
- **Entry point:** an `Edit` button in the pipeline detail header, beside the existing
  action icons.
- **`components/PipelineEditForm.tsx`** renders the editable fields, reusing
  `wizard/matrix.ts` for the same disable-with-reason gating as the wizard, and fetching
  the stream schema (`api.streamSchema(source_connection_id, stream)`) to populate the
  primary-key picker and cursor-column options.
- The locked route (source → stream → destination) renders read-only at the top so it is
  clear what this form cannot change.
- A short warning sits next to the primary-key picker: changing it makes the next run
  create a unique index on the new key, which ends the run in `CONFIG_ERROR` if the final
  table already holds duplicates on that key. Loud, not silent — so it is warned about,
  not blocked.
- On success: a toast (`<name>: pipeline updated`) and navigation back to the detail page.
  Failures surface the server message inline above the actions, consistent with the other
  forms.
- Client: `updatePipeline(id, body) => request<Pipeline>('PATCH', `/pipelines/${id}`, body)`.

## Testing

- `engine/tests/api/test_pipelines.py`: partial update touches only sent fields; matrix
  violation → 400; INCREMENTAL without a cursor → 400; behavioural change during an active
  run → 409; name/schedule change during an active run → 200; duplicate name → 409;
  cross-tenant → 404; unauthenticated → 401.
- `engine/tests/worker/`: a run whose prior checkpoint carries a *different*
  `cursor_column` starts from `None` rather than the stale value; a matching
  `cursor_column` still resumes from it.
- `web/src/components/PipelineEditForm.test.tsx`: locked route fields render read-only;
  an invalid write mode is disabled with its reason; submit calls `api.updatePipeline`
  with only the edited fields.
- Browser pass: edit a schedule interval and a write mode, confirm the detail page
  reflects them; attempt a behavioural edit during a run and see the 409 surface.

## Out of scope

- Editing the route (source/destination connection, stream) — locked by decision above.
- Editing `status` (pause/resume own it).
- Migrating or rewriting destination tables when the primary key changes.
- Versioning or an audit trail of configuration changes.
