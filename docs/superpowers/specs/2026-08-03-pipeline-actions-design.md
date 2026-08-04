# Pipeline Actions (Run now / Pause schedule) — Design

2026-08-03. Validated conversationally. Adds two user actions to the Pipelines page and
the pipeline detail page: trigger a run manually, and pause/resume the schedule.

## Goal

Users can (a) queue a run on demand without waiting for the schedule, and (b) stop a
pipeline's automatic scheduling and re-enable it later, both without touching the DB.

## Why no engine changes are needed

- **Pause:** the scheduler already selects only `Pipeline.status == PipelineStatus.ACTIVE`
  when enqueueing scheduled runs (`scheduler/service.py:39`) and skips retries for
  non-ACTIVE pipelines (`scheduler/service.py:112`). Setting `PAUSED` therefore stops both
  new scheduled runs and retry re-queues. `PipelineStatus.PAUSED` already exists.
- **Manual run:** the worker's claim query explicitly accepts `scheduled_for IS NULL`
  (`worker/service.py:50`), so a run inserted with a null `scheduled_for` is claimed on the
  next poll. Null also keeps the row out of the scheduler's partial unique dedup index on
  `(pipeline_id, scheduled_for) WHERE scheduled_for IS NOT NULL`, so a manual run can never
  collide with a scheduled one.

## API

Three new endpoints. No schema/migration changes.

### `POST /pipelines/{pipeline_id}/runs` → 201 `RunOut`

Route in `api/routes/runs.py` (the path's `GET` already lives there); service
`api/runs.py::trigger_run(session, tenant_id, pipeline_id) -> dict`.

- 404 `"Pipeline not found"` when the pipeline is missing or belongs to another tenant.
- **409 `"A run is already in progress"`** when any run for that pipeline is in
  `ACTIVE_RUN_STATUSES`. This is a correctness guard, not a convenience: staging tables are
  named per *pipeline* (`_dr_staging_<pipeline hex>`), so two concurrent runs of one
  pipeline would corrupt each other's staged data. The scheduler enforces the same rule.
- Creates `PipelineRun(status=QUEUED, attempt=1, scheduled_for=None, queued_at=now)` and
  returns it serialized via the existing runs `_serialize`.
- **Permitted regardless of pipeline status**, including `PAUSED` — pausing stops the
  *schedule*, not deliberate triggering. (Consequence, accepted: a manual run that fails on
  a paused pipeline will not be auto-retried, because retries require ACTIVE.)

### `POST /pipelines/{pipeline_id}/pause` → 200 `PipelineOut`
### `POST /pipelines/{pipeline_id}/resume` → 200 `PipelineOut`

Routes in `api/routes/pipelines.py`; service
`api/pipelines.py::set_status(session, tenant_id, pipeline_id, status) -> dict` reusing the
existing `_serialize`.

- Pause sets `PipelineStatus.PAUSED`; resume sets `PipelineStatus.ACTIVE`.
- Idempotent: pausing an already-paused pipeline returns 200 with the unchanged row.
- 404 `"Pipeline not found"` when missing or cross-tenant.
- The unused `PipelineStatus.DISABLED` is not surfaced and not reachable from the UI.

Action endpoints (not `PATCH /pipelines/{id}` with a status body) because pipelines have no
edit endpoint; a general PATCH would imply full editability that does not exist. Matches the
existing `POST /connections/{id}/test` precedent.

## Frontend

### `components/PipelineActions.tsx` (new)

Props: `{ pipeline: Pipeline; onChanged: () => void }`. Renders two `.btn-ghost` buttons in
a `.row-actions` wrapper plus an inline result line:

- **Run now** → `api.triggerRun(pipeline.id)`. On success shows `queued`; on `ApiError`
  shows the server detail (e.g. the 409 text). Calls `onChanged()` on success.
- **Pause schedule** when `pipeline.status === 'ACTIVE'`, else **Resume schedule** →
  `api.pausePipeline` / `api.resumePipeline`, then `onChanged()`.
- Both buttons disabled while a request is in flight.
- No confirmation dialogs: both actions are reversible and non-destructive.

**Run now is deliberately not disabled client-side when a run is active.** The
disable-with-reason idiom used in the wizard is for static configuration constraints;
active-run state is runtime state that can go stale between render and click. The server's
409 is the single guard, surfaced inline. This also avoids the list page fetching every
pipeline's runs.

### Client (`api/client.ts`)

```ts
triggerRun: (id: string) => request<Run>('POST', `/pipelines/${id}/runs`)
pausePipeline: (id: string) => request<Pipeline>('POST', `/pipelines/${id}/pause`)
resumePipeline: (id: string) => request<Pipeline>('POST', `/pipelines/${id}/resume`)
```

### Pages

- `pages/Pipelines.tsx`: new trailing `Actions` column (header + cell) rendering
  `<PipelineActions pipeline={p} onChanged={load} />`. The empty-state `colSpan` goes 6 → 7.
- `pages/PipelineDetail.tsx`: the same component in the page header, with `onChanged`
  re-fetching the pipeline and its run history so a triggered run appears immediately.

Status display needs no change: the existing `statusPill` maps `PAUSED` to `pill cancelled`
(grey dot) and `statusLabel` renders it as "Paused".

## Error handling

- 404/409 surface as `ApiError` and render inline in the component; no toast system exists
  and none is added.
- A failed action leaves state untouched; the user can retry.

## Testing

- `engine/tests/api/test_runs.py`: trigger creates a QUEUED run with `scheduled_for` null;
  trigger 409s when a run is in an active status; trigger succeeds when the pipeline is
  PAUSED; 404 for another tenant's pipeline; 401 unauthenticated.
- `engine/tests/api/test_pipelines.py`: pause sets PAUSED; resume sets ACTIVE; pause is
  idempotent; 404 cross-tenant; 401 unauthenticated.
- `web/src/components/PipelineActions.test.tsx`: renders "Pause schedule" for ACTIVE and
  "Resume schedule" for PAUSED; Run now calls `api.triggerRun` and shows the server error
  text on failure.
- Browser pass: trigger a run and watch it appear in the run history; pause a pipeline and
  confirm the label flips and the status pill reads Paused; resume it.

## Out of scope

- Cancelling an in-flight run.
- Surfacing `PipelineStatus.DISABLED`.
- Bulk/multi-select actions.
- Editing pipelines (no PATCH endpoint).
