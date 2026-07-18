# Web Form Layouts Rework — Design

2026-07-18. Validated with the user via visual mockups (single-page connection form,
picker-at-scale with 9 stubbed connectors, wizard Behavior step). Follows the flat-matte
direction in `2026-06-01`…`2026-07-18-web-ui-modernization-design.md`.

## Goal

Both forms feel clunky — the user confirmed all three causes: too many steps for the
content, ragged field layout, and dated controls. Rework: connection form becomes a
single page; the pipeline wizard collapses 6 → 3 denser steps; controls get modern
replacements (schema tables instead of comma-blobs/chips, preset interval chips instead
of raw seconds, real placeholders instead of "—").

**Supersession note:** the API/UX design doc and CLAUDE.md pin a 6-step wizard
("each step constrains the next"). The user approved collapsing to 3 steps; the guided
disable-with-reason principle is retained — constraints now interact visibly within
steps rather than across them. Update CLAUDE.md's wizard line when implementing.

## Connection form (`ConnectionForm.tsx`, used by ConnectionNew + ConnectionEdit)

Single page, no stepper (the 3-step Type→Configure→Review flow and its Review screen
are removed; `STEPS` state goes away).

**Picker (create mode):**
- Segmented control toggling `source` / `destination` role.
- Connector cards in a wrapping grid (`flex-wrap`, fixed ~180px min width): connector
  name (mono) + one-line description from the catalog entry. Selected card = accent
  border + faint tint (existing `.opt:checked` idiom).
- Catalog descriptions: the API `ConnectorCatalogEntry` currently has no description
  field — use `config_schema.description` if present, else omit the line. No API change.
- Selecting a connector collapses the picker to a one-line summary:
  `Source · postgres — Change`. "Change" reopens the grid; re-picking resets config to
  the connector's schema defaults (existing `changeConnector` behavior).
- A filter input above the grid renders **only when the role's catalog exceeds 8
  entries** (case-insensitive substring on name). With today's 2/1 connectors it never
  renders; no other layout change when it appears.

**Fields:** shown only once a connector is selected (create) or always (edit).
- Single column, max-width 460px. `Name` first.
- Grouped by inferred section: properties with `x-secret` render under a
  **Credentials** heading; all others under **Connection**. Headings are the existing
  `.label` style over a hairline top border. If a connector has no secret fields, no
  Credentials section renders.
- Short-field pairing: an integer/number property named `port` shares a row with the
  preceding text property (host). This is the only pairing heuristic — no generality
  beyond it (YAGNI).
- Tooltips (ⓘ + `data-tip`), enum radio-rows, and yes/no toggle switches keep their
  current rendering and CSS.
- Primary action `Create connection` / `Save changes`, disabled while required fields
  are missing (existing `missingRequired` logic — no longer gated behind a Next
  button). API errors inline above the actions. `Cancel` unchanged.

**Edit mode:** picker replaced by the collapsed summary without "Change" (role and
connector are immutable, as today). Secret fields keep the `•••••••• unchanged`
placeholder + keep-on-blank semantics unchanged.

## Pipeline wizard (6 steps → 3)

`Wizard.tsx` keeps all state, fetches, matrix logic (`matrix.ts` untouched), and the
step shell; the step bodies move to three components: `wizard/RouteStep.tsx`,
`wizard/BehaviorStep.tsx`, `wizard/ScheduleStep.tsx` (props in, callbacks out).

**Step header:** step title (h-level) + a mono crumb accumulating context:
step 1 `step 1/3`; step 2 `source.demo_customers → warehouse · step 2/3`; step 3 adds
nothing new. Replaces the 6-item `.steps` strip in the wizard (ConnectionForm no longer
has steps at all).

**Step 1 — Route (source & destination):** source-connection select; table/stream
select (placeholder text "Select a connection…" / "Select a table…", not "—"); a
read-only schema preview via `ColumnTable` (column, type, PK badge); then the
destination-connection select with the existing "Target table = source table
(<stream>) in the destination schema" note. Stream/schema load errors and loading
states inline. `canNext` = source + stream + destination. (The old standalone
Destination step folds in here — Behavior needs the destination for write/delete
gating, so it must be known before step 2.)

- Schema/PK data: `api.streamSchema` currently returns `{columns: Record<name, type>}`.
  If it carries no PK info, the PK badge is omitted and Behavior's PK table starts
  unchecked — check the actual response shape during implementation; do not extend the
  API in this work.

**Step 2 — Behavior (user-picked two-column layout):**
- Left column, three sections of option cards: Read strategy, Write mode, Delete
  handling. Option card = radio dot, mono value, plain-language description, and — when
  disabled — the reason inline in the card (`readReason`/`writeReason`/`deleteReason`,
  unchanged). Auto-correct effect (invalid write/delete flips to a valid value)
  unchanged.
- Cursor-column select renders under the Read strategy section only when INCREMENTAL is
  selected, options = schema columns.
- Right column: PK picker as `ColumnTable` in checkbox mode (checkbox, column, type),
  headed "Primary key — the dedup key". Columns stack at the existing 820px breakpoint.
- `canNext` = PK non-empty, write/delete valid, and cursor column chosen when
  INCREMENTAL.

**Step 3 — Schedule & review:**
- Schedule-type option cards (MANUAL still filtered out).
- FIXED_INTERVAL interval control: preset chips `15m · 30m · 1h · 6h · 24h` + a custom
  row (number input + unit select of minutes/hours). Chips set the value; a custom
  entry deselects chips. Stored state remains `intervalSeconds: number`; API unchanged.
- Pipeline name: auto-suggested `"<stream> → <destination name>"` once both are known,
  via `suggestName`; user edits win (suggestion only fills while the field is untouched).
- Review block: the `.spec` bar (source → destination, reused from PipelineDetail)
  plus `.kv` rows: read strategy, write mode, delete handling, PK columns, schedule.
- Validation **auto-runs on step entry** (and again if the user goes Back and returns).
  Result renders as a status line: ok "Pre-flight passed" / error list. The request
  failing (network) renders as a warning, not a blocker. `Create pipeline` stays
  enabled whenever a name is present — the server re-validates on create.

## New shared units

- `components/ColumnTable.tsx` — one table for schema display and PK picking.
  Props: `columns: Record<string, string>` (name→type), `selectable?: boolean`,
  `selected?: string[]`, `onToggle?: (col: string) => void`, `pkColumns?: string[]`
  (badge). Renders the flat `table.grid` style at small size.
- `lib/schedule.ts` — pure helpers, unit-tested:
  `INTERVAL_PRESETS: {label: string; seconds: number}[]`,
  `toSeconds(value: number, unit: 'minutes' | 'hours'): number`,
  `suggestName(stream: string, destName: string): string`.

## CSS (index.css)

New: `.seg` (segmented toggle), `.picker-grid` + `.picker-card`, `.picker-summary`,
`.form-section` (hairline-topped section heading), `.option-card` (restyle of `.opt`
with mono value line), `.chip-presets`, `.crumb`, `.field-pair`. Small-size variant for
`table.grid` (`.col-table`). Removed once callerless: `.wizard .steps`/`.step` (wizard
strip), `.pk`, `.chip`, `.opt` if fully superseded, `.summary`. Flat-matte rules apply
(no glows, 6/8px radii, sentence case).

## Error handling

- Connection create/update errors: inline `.error` above actions (unchanged path).
- Wizard stream/schema fetch errors: inline in Step 1, non-fatal (retry by reselecting).
- Auto-validation failure ≠ create blocker; server-side validation remains the gate.

## Testing & verification

- `lib/schedule.test.ts` — presets, `toSeconds`, `suggestName`.
- `ConnectionForm.test.tsx` updated to the single-page flow (picker → fields → create;
  edit keeps secrets).
- `matrix.test.ts` unchanged. Build + vitest green per task.
- Browser pass (docker compose): both forms, dark + light, edit mode, INCREMENTAL
  cursor path, disabled-with-reason rendering, preset chips, auto-validation.

## Out of scope

- API changes of any kind (interval stays seconds; no `x-group`, no PK in schema
  endpoint, no connector descriptions endpoint).
- Connector search beyond the >8 gate; MANUAL schedules; the deep-link/proxy bug
  (separate task); login form.
