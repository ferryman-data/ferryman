# Run Detail Panel — Design

2026-07-18. Validated conversationally: extend `RunsTable`'s existing expandable-row
pattern into a full run-detail panel. Explicitly **not** a modal (no dialog primitive
exists in the app; inline expansion is the established idiom) and **not** a `/runs/:id`
page (blocked on the deep-link/proxy bug; revisit after that fix).

## Goal

Surface the run data the table hides: the phase timeline (queue wait, extract+stage,
merge), worker/attempt/run-id, and `checkpoint_data` — the first things needed when
triaging a slow or wrong run.

## Data

No API changes and no extra fetch: the runs list (`RunOut`) already serializes
`id, pipeline_id, status, attempt, worker_id, queued_at, started_at, staged_at,
completed_at, records_*, error_message, checkpoint_data`. (`scheduled_for` is not
serialized — omitted from the panel.)

## Behavior (`components/RunsTable.tsx`)

- **Every** run row becomes clickable/expandable (today only rows with
  `error_message`). Clicking toggles the detail panel row; one open at a time
  (existing `open` state).
- Panel row (full-width `<td colSpan>`) contains, top to bottom:
  1. **Timeline strip** — four kv cells in a row: Queued / Started / Staged /
     Completed, each a short time (`when()`), with the phase duration between
     neighbors underneath: queue wait (queued→started), extract + stage
     (started→staged), merge (staged→completed). A missing timestamp renders "—" and
     its adjacent durations render "—".
  2. **Meta line** — `run <id>` (mono), `worker <worker_id>`, `attempt N`. Nulls → "—".
  3. **Checkpoint** — only when `checkpoint_data` is non-null: pretty-printed JSON
     (`JSON.stringify(v, null, 2)`) in the existing `.err-detail` code-block style,
     headed "Checkpoint".
  4. **Error** — existing `error_message` pre block, unchanged, headed "Error".
- Record counts are NOT repeated in the panel (already on the row).

## New helper (`lib/runs.ts`)

`formatBetween(startIso: string | null, endIso: string | null): string` — "—" when
either is null or the delta is negative/non-finite; else the same `Ns` / `Nm Ns`
formatting as `formatDuration`. Refactor `formatDuration` to use it internally
(duration = started_at → completed_at ?? now). Unit-tested.

## Presentation (index.css)

`.run-detail` panel: flat `--surface-2` inset block, small kv timeline strip
(`.run-detail .phases` = flex row of cells, label over value over duration), meta line
mono/muted, existing `.err-detail` reused for checkpoint + error. Sentence-case labels,
flat-matte rules (no new colors; durations mono).

## Testing & verification

- `lib/runs.test.ts`: `formatBetween` cases (both present, either null, negative);
  `formatDuration` existing cases must keep passing after the refactor.
- Browser pass: expand a SUCCEEDED run (timeline + checkpoint, no error block), a
  FAILED run (error block), a CONFIG_ERROR run (no started/staged → "—" phases), in
  dark + light.

## Out of scope

- API changes (`scheduled_for`, dedicated `GET /runs/{id}` consumption).
- A `/runs/:id` page or modal; copy-to-clipboard affordances.
