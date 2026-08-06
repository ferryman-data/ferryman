# Pipeline Disable — Design

2026-08-05. Validated conversationally. Adds a disabled state distinct from paused, with a
red status indicator.

## Context

`PipelineStatus.DISABLED` already exists in the enum but appears **nowhere else** in the
codebase. The scheduler filters `status == PipelineStatus.ACTIVE` for both new runs
(`scheduler/service.py:39`) and retries (`:112`), so DISABLED already stops scheduling —
identically to PAUSED. `trigger_run` does not check status at all, so manual runs
currently work in any state.

So the design question was not how to build it but what it should *mean*: without a
behavioural difference, red would signal a distinction that does not exist.

## User-validated decisions

1. **Disabled blocks manual runs too.** The ladder is:
   - **Active** — schedule runs, manual runs work.
   - **Paused** — schedule off, manual runs still work (a temporary breather).
   - **Disabled** — schedule off *and* manual runs rejected (a hard administrative stop).
2. **Disable from any state; enable always returns to Active.** No stored "previous
   status" to restore, so the result of enabling is always predictable and no migration is
   needed.

## API

Two endpoints mirroring the existing pause/resume pair, in `api/routes/pipelines.py`,
both delegating to the existing `pipelines.py::set_status`:

- `POST /pipelines/{pipeline_id}/disable` → 200 `PipelineOut`, sets `DISABLED`.
- `POST /pipelines/{pipeline_id}/enable` → 200 `PipelineOut`, sets `ACTIVE`.

Both are idempotent and 404 on a missing/cross-tenant pipeline, exactly like pause/resume.
Disable is permitted from `ACTIVE` or `PAUSED`.

**The behavioural change** is in `api/runs.py::trigger_run`: when the pipeline's status is
`DISABLED`, raise **409 `"Pipeline is disabled"`** instead of queueing a run. This check
goes after the existing row-lock and 404, and before the active-run check.

No scheduler change is required — it already skips anything that is not `ACTIVE`.

### Accepted limitation

A run already in flight when the pipeline is disabled is **not** cancelled; the executor
has already loaded its config and will finish. Disable prevents *new* runs. The app has no
run-cancellation mechanism at all today, and adding one is a separate, much larger feature.

## Web

- `components/PipelineActions.tsx` gains a third icon button: a slash/ban glyph to
  disable, swapping to a power glyph to enable when the pipeline is disabled.
- While disabled, **Run now and the pause/resume toggle are both disabled** with a
  `title` explaining why, so the UI states the rule rather than letting the user click
  into a 409.
- `lib/runs.ts::pipelineStatusClass` maps `DISABLED` to a new `pill disabled` class;
  `.pill.disabled::before` uses `--danger`, joining amber paused and green active.
- Client: `disablePipeline(id)` and `enablePipeline(id)`.
- The edit form is unchanged — status is owned by these action endpoints, not `PATCH`.

## Testing

- `engine/tests/api/test_pipelines.py`: disable from ACTIVE and from PAUSED both land on
  DISABLED; enable returns ACTIVE from either; both idempotent; 404 cross-tenant; 401
  unauthenticated.
- `engine/tests/api/test_runs.py`: triggering a disabled pipeline returns 409 with
  "disabled" in the detail; triggering a paused pipeline still succeeds (guards the
  distinction between the two states).
- `engine/tests/scheduler/`: check for an existing test asserting non-ACTIVE pipelines are
  skipped before adding one — do not duplicate coverage.
- `web/src/lib/runs.test.ts`: `pipelineStatusClass('DISABLED')` returns `pill disabled`.
- `web/src/components/PipelineActions.test.tsx`: the disable button calls
  `api.disablePipeline`; when disabled, the enable glyph shows and Run now is disabled.
- Browser pass: active → paused → disabled → enabled, confirming the red indicator, that
  Run now is genuinely blocked while disabled, and that the scheduler stops queueing.

## Out of scope

- Cancelling in-flight runs.
- Hiding disabled pipelines from the Pipelines list.
- Bulk enable/disable.
- Restoring a remembered previous status on enable.
