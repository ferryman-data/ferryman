# Web: wizard, pages, behaviour and accessibility decisions

Moved verbatim from CLAUDE.md on 2026-10-24. This is the record of why things are the way they are: measurements, incidents, review findings (`review M-14`, `UX review UX-08`) and the history behind each rule. Sessions don't load it and it is not kept current: the rules are in `CLAUDE.md`, `engine/CLAUDE.md` and `web/CLAUDE.md`, and the code has the final word. Record a new decision as a dated section at the end of the file it belongs to, rather than rewriting an old one.

## API + Web UX (in progress)

Building the first external interface: a **FastAPI** service + a **React SPA** for
self-service pipeline authoring, connection management, and run monitoring. Full design:
`docs/superpowers/specs/2026-06-01-dataroute-api-and-ux-design.md`.

**Settled decisions:** mixed technical/non-technical internal users → guided wizard with
guardrails + ⓘ tooltips, but **admin/technical density** (sidebar nav, dense tables), not
dumbed-down. Sidebar IA: **Overview · Pipelines · Connections · Runs**. 3-step authoring
wizard (Route → Behavior → Schedule & review; superseded the original 6-step design per
`docs/superpowers/specs/2026-07-18-web-form-layouts-design.md`) with the strategy/mode
matrix **constraining options within steps**; invalid options are **hidden, not
disabled-with-reason** (reversed 2026-08-08 — the earlier disable-with-reason design traded
a cleaner form for discoverability, and the cleaner form won). The Behavior step's three
sections **narrow downward only**: the source gates read strategy, read strategy gates write
mode, and read strategy + write mode gate delete handling. Write mode is deliberately *not*
narrowed by delete strategy even though the server enforces that relation — two-way hiding
would let the pair conceal each other's options, stranding a user who picked `SOFT_DELETE`
with no route back to `APPEND`. The delete strategy auto-corrects instead, which is what the
auto-correct effect in `Wizard.tsx` and `PipelineEditForm.tsx` is for; both need `writeMode`
in their dependency lists for that reason.
They also depend on the destination connector, which exists only once the connector catalog has loaded (possibly after the options), or a draft restored before it arrived stayed on a mode the destination rejects; the wizard has a read-strategy effect for the same late-catalog case.
Choices tied to the route reset **in the
handlers**, not an effect: `selectSource` clears the primary key and cursor and moves the read
strategy to one the new source supports; `selectStream` clears the primary key and cursor; the
Behavior step's Next also requires a supported read strategy and PK/cursor columns that exist in
the current table (after Back + another source, the old CDC choice and PK used to stay selected
invisibly and be submitted — review H-12).
The Route step is driven by the source connector's namespace, not by any assumption about schemas: with a namespace declared and not fixed by the connection, the selector (labelled with the connector's word) comes first and no table is listed until one is chosen; a connection that fixes it shows the selector disabled on that value and lists tables at once; a source with none shows no selector.
Changing the namespace clears the table, key and cursor and reloads the tables, like `selectSource`; a restored draft waits for the connections and the catalog before listing anything, since only they say whether a namespace must be chosen first.
The wizard sends `read_config.namespace` only for a choice the connection did not make, beside `cursor_column`.
Tables that already have a pipeline are listed disabled with "Pipeline already configured: <name>" (`Select` options take `disabled` and `note`; keyboard navigation skips them).
The label and the note are separate spans, and only the label shrinks (with an ellipsis; the whole text is the tooltip): a 97-character SQL Server table name pushed the reason out of sight before.
A SQL Server source table of that length was checked end to end against a real SQL Server: listed, its schema and primary key read, the default destination name refused on Postgres with the hint to name the destination table, an explicit name accepted, and the run copied its rows.
The destination half is rendered from the destination's `target_schema` (`wizard/TargetFields.tsx`, presentational like `RouteStep`; the wizard holds the state): the schema field is a `Select` of the destination's namespaces plus "Create a <label>…" when `creatable`, locked when the connection fixes it, and the table is a text input.
Only what the user typed is state (`destNsEdit`, `destTableEdit`, empty = default); the defaults are derived in render from `x-default-from` (`source.namespace` → the source's effective namespace, `source.stream` → the stream, falling back to the destination's own default namespace), so changing the route can't leave a stale default and needs no effect; the route handlers clear the typed values.
A default table that another pipeline already writes (from `GET /connections/{id}/targets`) becomes `<source namespace>_<table>` if that is free; a typed name is only reported.
A destination namespace that is not on the destination shows "<Label> '<x>' doesn't exist on the destination" with a "Create it" button, which calls `POST /connections/{id}/namespaces`; Next is blocked with the reason until it exists, and `blocker`/`reachable` share `targetProblem()`.
The wizard sends `target_config` (`{namespace, table}`, only `{table}` when the connection fixes the namespace) with pre-flight and create, and nothing for a destination that declares no `target_schema`.
The header and the review summary both name the route as `<connection> · <namespace>.<table> → <connection> · <namespace>.<table>` (`components/RouteLabel`, and `lib/target.ts:routeEndText` for the plain-text header; the review used to say `pg-src.orders` with a dot); pipeline detail and the edit form use the same component, so the route reads one way everywhere, and the suggested pipeline name is built from the qualified source stream so same-named tables don't suggest the same name; it is derived from the current route (only what the user typed is state, `nameEdit`), so changing the source or destination before saving updates it, and a typed name is kept.
`PipelineEditForm` has the same hazard for the *saved* key and cursor: once the schema loads it deselects a key column, or clears a cursor, that the table no longer has and shows a notice, which blocks Save until a valid one is picked (they were invisible in the column list, so couldn't be unticked); if the schema can't be read it blocks nothing, so a down source doesn't stop a rename.
Column existence is `Object.hasOwn(columns, name)`, never `in`, which also matches inherited names such as `constructor`.

**Visual mockups must render in the app's real fonts** (UX review UX-01). The brainstorm
companion's frame template sets only `font-family: system-ui` and loads no web fonts, and none of
the app's web fonts (then Bricolage Grotesque, Hanken Grotesk and JetBrains Mono; now IBM Plex Sans
and IBM Plex Mono) is installed locally — so every mockup
approved before 2026-10-11 was seen in SF / Helvetica / Courier, and its typography was never
really approved. Every mockup fragment must start with the Google Fonts `<link>` copied from
`web/index.html` (the single source; don't paraphrase the URL), and use the token hex values from
`web/src/index.css`. Check the result with Chrome's `CSS.getPlatformFontsForNode` (via CDP), not
`document.fonts.check()`, which returns true when no face is registered at all. Re-approve the
typography of any older mockup before treating it as a spec.

**Build status** (built in small TDD-committed slices; all three phases are done):
- **Engine additions and the FastAPI service (`dataroute.api`): done.**
  Auth, catalog (`/catalog/connectors`, `/catalog/options`), connections (CRUD + `test`/`streams`/`schema`), pipelines (CRUD, pause/resume/disable/enable, `/pipelines/validate`) and runs: `GET /runs`, `GET /pipelines/{id}/runs`, `POST /pipelines/{id}/runs` (trigger), `POST /runs/{id}/cancel`.
  Runs are tenant-scoped, filterable by pipeline and status, newest first; there is no `GET /runs/{id}`.
- **React SPA (`web/`, Vite + React 19 + TS): done.**
  App shell and auth, connections (a form rendered from `config_schema`, `x-secret` as a password field, Test/Delete, edit), the catalog-driven wizard, and run monitoring (`components/RunsTable` triage pills and expandable errors, `lib/runs.ts` helpers; Overview, global Runs, the `/pipelines/:id` detail page).
  Exercised end to end against a live `dataroute-api` container with real Postgres, and in a real browser (2026-08): login, the wizard, run monitoring, the pipeline actions, the Vite `/api` proxy and cookies.
  The production web image is `web/Dockerfile --target web` (nginx; `/api/*` to `$API_UPSTREAM` with the prefix stripped, `index.html` for every other path, a missing `/assets/` file is a 404): `web/check-image.sh` tests it against a stub API and CI's `web` job runs it.
  The default target stays the Vite dev server, so compose is unchanged; keep `dev` the last stage.
  The vitest count grows with the suite: check `cd web && npm test` rather than trusting a number here.
  - **Dev:** `cd web && npm run dev` (Vite :5173 **proxies `/api` only** → `:8000`, stripping
    the prefix, so cookies are same-origin, no CORS; target overridable via
    `VITE_API_TARGET`). **All SPA API calls go under `/api`** (single prefix applied in
    `api/client.ts`; API routes themselves stay unprefixed).
    **Async state is latest-request-wins** (`lib/latest.ts:useLatestRequest`): each fetch takes
    a ticket and only the newest may set state — a slower response for a page, filter or source
    the user had already left overwrote the newer one (review M-22). Use it for any fetch whose
    inputs can change while it's in flight.
    **A page's requests each get their own error slot** (`lib/errorSlots.ts:useErrorSlots`): with one shared error, a request that succeeded cleared another's failure (`Runs`: a good runs fetch hid a failed pipelines load); a list page's own reload clears its error on success (`Pipelines`, `Connections`, `AdminUsers`).
    **A page keyed by a route param is remounted on it** (`PipelineDetail`, `PipelineEdit`, `ConnectionEdit` render an inner component with `key={id}`): the router reuses the instance when only the id changes, which kept the previous object's data, page and filter on screen and let its late responses overwrite the new one.
    **Screens follow a run in flight by polling** (`lib/usePolling.ts`, 3 s): `Pipelines`, `Overview`, `Runs` and `PipelineDetail` re-fetch only while something on screen is QUEUED, CLAIMED, RUNNING, STAGED or MERGING, so polling starts when a run appears (Run now, or a reload that finds one) and stops by itself when everything has finished; a hidden tab doesn't poll and refreshes once when it is visible again.
    Each fetch is latest-wins, so a slow poll can't overwrite a newer reload.
    `components/StageProgress` shows where a run is as five segments (the stages in `lib/runs.ts:STAGES`, which also defines `isActive`) and deliberately no percentage: the total is never known.
    The Extract column of a running row is a live count: the executor sets `records_extracted=0` on the RUNNING transition (a run handed back or reclaimed keeps its partial count while queued) and writes it, fenced, after each staged batch (`batch_size`, default 1000); STAGED writes the total.
    A FAILED run therefore shows the rows staged before it failed in its own row; the record totals on Overview and pipeline detail leave it out (successful runs only).
    Measured at 1.5 M rows and the default batch: about 0.3 s (3%) on a 9 s extract, inside the old code's own spread.
    **Known limit:** a screen with nothing in flight doesn't poll, so a run the scheduler starts while it is open appears on the next reload or action.
    **One focus indicator** (UX review UX-04): a global `:focus-visible` 2px solid `--accent` outline at
    2px offset (≥3:1 on every surface in both themes); destructive confirm buttons recolour it to
    `--danger`. Don't add per-component focus rings or `outline: none` on controls — the old
    button-only halo measured 1.1–2.2:1 and links fell back to the browser's blue ring. The shell
    starts with a "Skip to content" link to `<main id="main" tabIndex={-1}>`. Every page has exactly
    one `h1` — its title (or `Breadcrumb`; on Login, the wordmark); card and dialog titles (wizard
    step, `ConfirmDialog`) are `h2`. Pages used to start at `h2` with no `h1` (UX review UX-33). `ConfirmDialog` cannot be dismissed (Escape, backdrop, Cancel) while `busy`, ignores a backdrop click that began as a press inside the dialog (a text drag), and wraps Shift+Tab from its container.
    **Native controls follow the app theme** (UX review UX-06): each theme block sets `color-scheme`
    (`dark` on `:root`, `light` on `:root[data-theme='light']`). Without it the browser picked from
    the OS, so radios, checkboxes, spinners and scrollbars rendered white on a dark app.
    **Text tokens meet WCAG AA** (UX review UX-03): `--text`, `--text-2`, `--muted` and the status
    colours keep ≥4.5:1 on `--bg`, `--surface` and `--surface-2` in both themes — dark `--muted` was
    3.55:1 on table headers. Check a new or changed token against all three. Light `--accent` is
    `#4b790f` (was `#4d7c0f`: 4.49:1 on `--surface-2` and 4.39:1 on the primary-key tag's
    `--accent-soft` fill); its only text use is that tag, so check accent text on `--accent-soft` too.
    **A form's primary action is a `type="submit"` button inside a real `<form onSubmit>`** (UX review
    UX-02): the primary style is `.form .actions button[type='submit']`, so a `type="button"` primary
    rendered as an unstyled browser button (connection form, create user). Use `noValidate` and gate
    submission in `onSubmit`; every other button inside the form must be `type="button"`.
    **The wizard has a URL** (UX review UX-07): `/pipelines/new` (`pages/PipelineNew.tsx`), with the
    step in `?step=N` (1-based; a step the draft hasn't reached is capped to the first incomplete one,
    replacing the URL); only an integer names a step, so `?step=2.5` is step 1 and is normalised in the URL — a fractional index matched no step and rendered an empty card and the choices in a `sessionStorage` draft (`wizard/draft.ts`, type-checked on
    load, cleared on create and Cancel). A restored connection that no longer exists is dropped with
    the table, key and cursor that hung off it. "Add a connection" links to
    `/connections/new?from=wizard`, which returns to the wizard. It used to be state inside
    `/pipelines`, so a reload, browser Back or that link threw every choice away.
    **Run triage leads with the verdict** (UX review UX-08): the expanded run shows
    `lib/runs.ts:errorHeadline` (the last exception line of the stored `traceback.format_exc()`,
    module path dropped, and the class name too for `PipelineConfigError`, whose message is written
    for the user), then `retryLine` (CONFIG_ERROR is terminal; FAILED gives "Attempt N of M" and
    whether another attempt is coming), with the full traceback in a closed `<details>`. The retry
    state comes from the API, not the SPA: `RunOut` carries `max_attempts` (`max_retries + 1`),
    `scheduled_for`, and for FAILED runs `retry` (`exhausted` | `retried` | `pending` | `superseded` |
    `inactive`) and `next_attempt_at`, computed by `api/runs.py:_retry_state` beside the scheduler's
    rule (only the latest run of an ACTIVE pipeline is retried, while `attempt <= max_retries`, and
    the retry is the very next run, at `attempt + 1`). Change one, change the other.
    **Runs table typography** (UX review UX-09): pipeline names in the UI face at medium weight
    (`td.pipeline-cell`), Started as a short mono date (`lib/runs.ts:shortWhen`, "Oct 11, 8:50 PM" —
    the expanded panel keeps full timestamps), and `th.num` headers in the UI face, right-aligned
    over their figures; only the numbers themselves are mono. Extract and Write show a real `0` for a SUCCEEDED run (every phase was reached) and a dash otherwise, since the counts default to 0; Skipped keeps the dash.
    **The connection form renders the connector's `config_schema`** (UX review UX-10), so presentation
    lives in the schema: every property has a `title` (the label; the key, sentence-cased, is only a
    fallback), free-text fields have `examples` (the first is the placeholder), `user` carries
    `"x-group": "credentials"` (filed with the `x-secret` password under Credentials), and
    `"x-pair": true` puts a field on the row of the one before it (Host+Port, Database+Schema), so
    property order is layout order. `tests/connectors/test_validation.py` holds every connector to
    this. JSON Schema ignores these keywords, so validation is unchanged. Single column, max-width
    460px; `Name *`; roles read Source/Destination.
    A new connection starts with two groups of the wizard's option cards (`fieldset.picker-step`, `.choice-grid`): Role, as radios with a line on what each is for, the chosen one ringed in the accent, then Connector, as buttons with a chevron because picking one moves straight on to its settings.
    A connector card is titled by its product name with the key beneath in mono, and the summary over the form names it the same way: the name is the connector's own `display_name` (`BaseSource`/`BaseDestination`, `PostgreSQL`, `SQL Server / Azure SQL`), published by `/catalog/connectors` (the key when a connector declares none; `test_validation.py` requires every connector to declare one), where the SPA used to keep a hard-coded list that a new connector was missing from.
    It was a segmented toggle whose choice was one shade of fill (invisible in the light theme, and announced as two plain buttons) over grey cards like the inputs.
    While choosing, the form is not a card (`.form.picker-page`, `--w-form-wide`): the cards stand on the page like pipeline detail's, on `--surface` with `--shadow-sm` (the chosen one's accent wash laid over that surface, not over the backdrop), in a grid of at least 240px columns, so "SQL Server / Azure SQL" fits on one line; inside the 460px card they were 200px, wrapped, and were cards on a card.
    Once a connector is picked the settings are the usual 460px card.
    A field with an `enum` (sslmode, the ODBC driver) is a plain radio group (`.radio-row` of `.radio-inline`, even thirds past three options): the radio's accent dot marks the choice, with no box per option; each used to be a bordered box ringed and tinted in the accent when chosen.
    **Where a pipeline reads and writes is the server's answer** (`PipelineOut.reads_from` and `writes_to`, each `{namespace, table}`): `api/pipelines.py:_places` runs `effective_source` and `effective_target` (the executor's own rule, both built on `validation.effective_namespace`: the pipeline's value, else the connection's, else the connector's default, which the "taken tables" matching uses too), with one query for all the source connections and one for all the destinations, and the list and detail only display them through `lib/target.ts:writesToText`; a connector that is no longer installed gives `{namespace: null, table}`.
    **The Pipelines list shows health** (UX review UX-11): a Last run column (status pill + relative
    time, "Never" without one), a Route column (`src.orders → dst.orders`, each end capped at 13ch, the whole route the tooltip; it replaced separate Stream and Writes to columns), the pipeline's status beside its name only when it isn't Active (a column of "Active" cost the 84px the name needed at 1280px), the schedule as a cadence (`lib/schedule.ts:scheduleText` — "every
    15m", "SLA 1h", "Manual", with `scheduler/evaluator.py`'s defaults for omitted keys) and a
    client-side name filter. A row's `onClick` navigation skips clicks that came from its own link (`closest('a')`): the click bubbled and navigated twice, and a ctrl/cmd-click on the link also moved the current tab. `PipelineOut.last_run` (`{id, status, queued_at, completed_at}`) comes
    from one latest-run-per-pipeline window query (`api/pipelines.py:_latest_runs`); every endpoint
    that returns a pipeline includes it.
    **Pipeline detail is a key/value grid** (UX review UX-12): the route label (`components/RouteLabel`, each connection linked) heads the card, the status sits under the title like a list page's subtitle (not among the action buttons), then a `<dl class="kv">` with sentence-case
    keys — Read, Write, Delete, Primary key, Cursor (INCREMENTAL only), Schedule (as a cadence),
    Next run (when there is one), Description (when set) — laid out as tiles, each pair in its own `div` with the key above the value, in an `auto-fit` grid of at least 112px columns, so the seven settings share one row from 1280px up and two columns on a phone (one column of key/value rows left most of a wide card empty); the description is a second `dl.kv` below, because an item spanning `1 / -1` keeps every auto-fit column and brings the empty space back —
    and a health line: the pipeline's `last_run` plus "N of the last M runs
    failed" (FAILED + CONFIG_ERROR) from its own `limit: 20` runs request, separate from the paged,
    filterable table.
    Between the tiles and the health line, the homepage's metric strip (`.metric-strip.totals`, flattened into the card) gives Records read, Inserted, Updated and Deleted from `GET /pipelines/{id}/stats` (`runs:view`; `api/runs.py:pipeline_stats`): sums over the pipeline's **successful** runs only, since a failed run's extract count is partial and its retry reads the same rows again, added up by the server so they don't move with the table's page.
    `changes_counted_since` is the first successful run with change counts; the strip says "since <date>", or "not recorded yet" when the pipeline has only older runs.
    Overview's strip starts with the same four cells, tenant-wide, from `GET /runs/stats` (`runs:view`; `api/runs.py:run_stats`): both endpoints are `_stats` over a different scope and answer `RunStatsOut`, and both pages render `components/RecordTotals`, so the rule can't drift between them.
    Overview reloads them with its runs, so polling moves them as runs finish; its Succeeded and Failed cells still count the recent runs listed below and say "of the last N runs".
    (Overview used to add up the last 50 runs of every status in the browser, failed runs' partial extracts included.)
    **Run charts** sit between the card and the run history, over the last 30 successful runs (their own `pipelineRuns(id, {status: 'SUCCEEDED', limit: 30})` request): "Rows per run" (lines: read, inserted, updated, deleted) and "Run timing" (stacked columns: queued, extract, merge, from `queued_at`/`started_at`/`staged_at`/`completed_at`).
    Built with **Recharts** (`components/RunCharts.tsx`, the data in `lib/runCharts.ts`), loaded with `React.lazy` so its ~110 KB gzipped reaches only this page (the main bundle stayed at ~104 KB).
    Colours are `--chart-1…7` in both theme blocks, taken from the data-viz reference palette and run through its validator against `--surface` in each theme with `--pairs all` (lines cross, so any two series can meet): 1–4 the row series (blue, green, yellow, magenta), 5–7 the timing ones (orange, aqua, violet), so no colour means two things on one page.
    Every colour is at least 3:1 on its surface: the light theme's yellow, magenta and aqua are the reference steps darkened in OKLCH (same hue and chroma), where the originals were 2.1–2.7:1 on white.
    The rows were orange and yellow beside each other before, nearly identical to deutan vision (ΔE 4.8 dark, 1.4 once the yellow was darkened); no four of the seven hues clear ΔE 8 for every pair in both themes, and the closest pair left, green and yellow, is ~7 (protan), so Updated also has square markers and a square swatch (`Series.square`).
    Every chart keeps a "View as table" `<details>` with every value (a `table.grid`, so it has phone cards and `data-label`s), and a legend in text colours: never colour alone.
    A run from before the change counts shows "—" in the table and a note under the chart, never a zero; the x axis shows times of day when every plotted run falls within one day (dates repeated "Oct 23" otherwise).
    **Next run is the scheduler's own answer**: `scheduler/evaluator.py:upcoming_run(pipeline, last_run)` is the single rule for what is queued next (`UpcomingRun(at, attempt, kind)`, `kind` = `scheduled` | `retry`, or `None` for a pipeline that isn't ACTIVE, a MANUAL one with nothing to retry, or one with a run in flight).
    Both scheduler passes read it, each acting only on its own `kind` and keeping their order, and `PipelineOut.next_run` is built from it with the latest run `_latest_runs` already loads.
    Don't restate the rule anywhere else; `api/runs.py:_retry_state` answers a different question (what became of a past failure).
    A run's `scheduled_for` equals the `at` predicted for it (checked against a real scheduler over five consecutive runs).
    The page shows `lib/schedule.ts:nextRunText` ("in 12m", "due now", "Retry, attempt 3, in 2m"), re-evaluated every 15 s by `lib/useNow.ts`, and polls once the time has come so it finds the run the scheduler queues; if the scheduler is down it keeps polling every 3 s while the tab is visible.
    The time is a prediction: a tick runs every `scheduler_interval_seconds` (10 by default), so "due now" can lag, and a run that finishes or fails changes the answer.
    **One breadcrumb, and related objects link to each other** (UX review UX-13): every detail, edit
    and new page heads itself with `components/Breadcrumb` — `Section / Object / Action` (Pipelines /
    name / Edit, Connections / name / Edit, Pipelines / New pipeline), the last crumb
    `aria-current="page"`; list pages keep a plain title. A run's pipeline name links to the
    pipeline (the link stops propagation so it doesn't toggle the row), and pipeline detail's source
    and destination link to their connection pages. `RunsTable` now needs a router in tests.
    **Row actions name their object** (UX review UX-14): an icon button repeated per row carries the
    row's name in its `aria-label` — "Run orders now", "Pause schedule for orders", "Disable orders",
    "Delete orders", like Connections' "Test demo-src" — while `title` keeps the short visible
    tooltip. Identical names made a screen reader announce five "Run now" buttons in a row. Every
    row delete is `components/DeleteButton` (trash `btn-icon danger`, `label` + `title`) — Users had a
    red text link and the icon was copied per file (UX review UX-26).
    **ⓘ tips are buttons beside the label, not inside it** (UX review UX-15): each connection-form
    field is a `div.field` holding a `<label htmlFor class="field-label">` (title only; the `*` is
    `aria-hidden`, `required` carries it), a `<button class="tip" aria-label="About <title>">`
    followed by a `role="tooltip"` `.tip-text` shown on `:hover` and `:focus` (hidden with
    `visibility`, so `aria-describedby` still reads it), and the input with `aria-describedby`
    pointing at that text. No `title`. Inside the label the tip's text became part of every field's
    accessible name ("Host * ⓘ Database server hostname…"), a hover-only span shut out keyboard and
    touch users, and `title` doubled the tooltip. A button can't sit inside a `<label>`, which is
    why the field is a `div`; `.field-pair` children are matched by position, not as `label`.
    **Every `table.grid` sits in a `div.table-scroll`** (UX review UX-17): the wrapper scrolls
    sideways, clips the corners and carries the shadow, so a wide table pans inside its box instead
    of the whole content pane (at 375px Pipelines measured 807px wide). The table itself must not be
    `overflow: hidden`, or a sticky cell inside it never sticks. Columns go in two tiers: `wide-col`
    is hidden below 1600px (Pipelines: Read, Write) and `opt-col` up to 1023px (Pipelines: Route, Schedule; Runs:
    Duration, Skip). `actions-cell` is sticky on the right at every width, with a fade the panned row slides under,
    so a table wider than its box never carries its actions off-screen; every table with row actions uses it
    (Users didn't, and its buttons were off-screen on a phone). New tables get the wrapper, an `actions-cell`
    for row actions, and their low-value columns a tier.
    **Up to 640px a list table is a stack of cards, not a sideways pan** (`index.css`, `table.grid:not(.col-table)`): each row is a two-column card, the first cell its full-width title, every other cell labelled from its own `data-label` (which must equal its column header; `test/cards.ts:expectCardLabels` checks it in each list page's test), `card-full` cells (Pipelines' Route, a role's Description, audit Details) and the actions take the full width, and the actions sit on the right under a hairline instead of sticky.
    The column tiers don't apply to cards: a card shows every column, `wide-col` and `opt-col` included (the card rule outranks the tier rules), since it stacks them instead of squeezing them.
    A cell a card should leave out says so itself with `card-hide` and carries no `data-label`: a run's Duration and Skip, which made every run card six fields tall, and an audit event's Details when it has none (a sign-in, a create), which showed the label over nothing.
    The primary-key picker (`table.grid.col-table`) stays a table and still pans in its wrapper: its checkbox columns only read as a grid.
    A new list table needs `data-label` on every cell but the first, the actions and any `card-hide` cell.
    Not checked: whether a screen reader still announces a CSS-restyled table as a table on every browser.
    **Up to 1023px the sidebar is a drawer behind a menu button** (it was 640px, which left a tablet about 540px beside the sidebar; `DRAWER_QUERY` in `Layout.tsx` and the media query in `index.css` must agree) (`components/Layout.tsx`): a slim `.topbar` carries the brand and a three-line `.menu-toggle` (`aria-expanded`, `aria-controls="sidebar"`, label "Open menu"/"Close menu"), and the sidebar slides in from the left over a `.sidebar-backdrop`.
    It closes on a link, the backdrop, Escape (focus returns to the button) and on leaving drawer width (`matchMedia`); opening moves focus to the first link.
    A closed drawer is `visibility: hidden` (set after the slide-out), not just off-screen, so its links are out of the tab order and the accessibility tree; the top bar, the button and the backdrop are `display: none` above 1023px, and the drawer's own brand is hidden below it, so one brand shows at any width (the DOM holds two, so tests use `getAllByText('DataRoute')`).
    While it is open the page behind (`main` and the skip link) is `inert`, so focus and screen readers stay out of it, and Tab and Shift+Tab loop through the button and the menu's links (a focus that has strayed outside comes back to the button); checked with the real keyboard, since jsdom doesn't implement `inert`.
    **A disabled wizard button says why** (UX review UX-18): `Wizard.tsx:blocker` returns the first
    unmet requirement in the order the step shows its fields ("Pick a cursor column for
    INCREMENTAL.", "Pick at least one primary-key column.", "Give the pipeline a name."); it is
    both the gate (`disabled={Boolean(why)}`) and the text under the buttons, which Next/Create
    reference with `aria-describedby`. One function, so the button and its reason can't disagree.
    The primary key and cursor carry a `.req` "Required" tag.
    **The source's own primary key is used when it has one**: `SourceSchema.primary_key` (the PRIMARY KEY constraint's columns in key order, empty for none or a view; a unique index that is not the primary key doesn't count, and Postgres `INCLUDE` columns are left out; Postgres reads `pg_index`, SQL Server `sys.indexes` with `is_primary_key`) goes out in `/streams/{stream}/schema` as `primary_key`.
    The wizard holds only what the user ticked (`pkEdit`) and the source's key (`sourceKey`); the effective key is derived (`sourceKey` if it has one, else `pkEdit`), so the key is preselected and `ColumnTable` shows it `locked` (disabled, with a "taken from the source's own key" note) and there is nothing to keep in sync; a table without a key stays editable, and changing the table starts over.
    The edit form uses it too, but only where that changes nothing: the key is locked when the pipeline's saved key is the same set of columns as the source's (`keyLocked`), and a pipeline on a different key stays editable with a note giving both keys (`keyDiffers`).
    Locking a different key would rewrite it on the next save of anything, a rename included; if the schema can't be read nothing is locked.
    **Picking CDC lists the source's prerequisites** (UX review UX-19): a source declares
    `BaseSource.cdc_prerequisites: list[str]` (default `[]`; `PostgresSource`: wal_level=logical,
    wal2json installed, wal2json in `output_plugin_libraries` from 16.15, a REPLICATION user),
    `/catalog/connectors` publishes it for sources that offer CDC, and `BehaviorStep` shows it in a
    `role="note"` under the read strategies while CDC is selected (wizard and edit form). It is the
    human-readable twin of `cdc_prerequisite_problems()`, which checks the live source at
    pre-flight — keep the two in step.

    **Enums are shown in words where a user picks or reads a state** (UX review UX-25): run statuses
    through `lib/runs.ts:statusLabel` ("Config error") in tables *and* the status filter, roles as
    "Admin"/"Member" (`AdminUsers.tsx:ROLES`). Read strategies, write modes and delete strategies
    stay as their enum names — they are the technical vocabulary the wizard teaches.
    **Their badges differ per value** (`lib/behaviorTags.ts:behaviorTagClass`, `.tag.tone-blue/violet/magenta`, inks `--tag-*` in both themes): within each setting every value looks different (FULL_LOAD, MERGE and IGNORE keep the neutral tag; INCREMENTAL and APPEND blue; CDC and SOFT_DELETE violet; REPLACE and HARD_DELETE, the two that remove destination rows, magenta), so a Read or Write column can be scanned.
    Hues repeat across settings, which is safe only because each tag sits under its own column or tile label. The tones avoid the status colours, the lime and the chart series; the wash is the ink at 14% mixed with transparent, and the ink is ≥4.5:1 on it over `--surface` and `--surface-2` in both themes.
    Connector, role and "Built in" tags stay neutral: roles are unbounded (custom roles) and none of them is a behaviour.
    **Lists are `null` until loaded** (review L-23): a table shows "Loading…" before the first
    response, its empty-state copy only after a response with no items, and neither after a load
    error (`lib/listState.ts:listStatus`; `RunsTable` takes `runs: Run[] | null` + `error`). Starting
    lists at `[]` showed "No pipelines yet" while loading and beside load errors. An empty result
    under an active filter is a third state: `RunsTable` takes `onClearFilters`, passed only while a
    filter is set, and then says "No runs match these filters · Clear filters" (UX review UX-21). `Pagination` moves to the last page that exists when a shrunken result leaves the current one past the end, and `pageRange` reads such a page as the last (it showed "21–15 of 15").
    `request()` turns FastAPI's 422 `detail` list into `field: msg; …` (it rendered
    `[object Object]`), and reports any 401 except from `/auth/login` through `onUnauthorized`,
    which `AuthContext` uses to drop the user — a session revoked mid-use (M-01 makes logout and
    password resets do that) used to leave a signed-in shell erroring on every page (review M-23).
    When it drops a user who *was* signed in it sets `signedOutReason`, which Login shows as a
    `role="status"` notice; a never-signed-in 401 or a deliberate sign-out sets none (UX review UX-31).
    The initial `/me` sets one too when it fails with anything but a 401 (server down, a 500) — "Could not check your session (…)" — since the plain sign-in page made a valid session look like a sign-out.
    `POST /auth/logout` without a session is a 204 (`test_logout_without_a_session_is_a_204_not_a_401`), so signing out with an expired cookie never hits the 401 handler.
    Proxying bare paths like
    `/pipelines` shadowed the SPA's own routes — a hard refresh returned the API's JSON
    instead of `index.html`; any prod reverse proxy must forward `/api/*` with the prefix
    stripped and serve `index.html` for everything else. `npm run build`, `npm test`
    (vitest), `npm run lint` (clean as of review L-30 — keep it that way; CI's `web` job runs it, with `npm test` and the build, on every pull request).
    **Formatting is Prettier's** (`web/.prettierrc`: no semicolons, single quotes, 110 columns, the closest fit to the hand-formatted code it replaced; `prettier` pinned exactly, unlike the other dev dependencies, because Prettier changes its output in minor releases): `npm run format` rewrites `src`, `npm run format:check` is the CI step, so run `format` before committing.
    Never run Prettier on these files without the config: its defaults (double quotes, semicolons, 80 columns) rewrite every line.
    The one-time reformat is listed in `.git-blame-ignore-revs`, which GitHub's blame honours; locally run `git config blame.ignoreRevsFile .git-blame-ignore-revs` once per clone. The two auto-correct effects carry a reasoned
    `react-hooks/set-state-in-effect` disable; `only-export-components` allows the `useAuth`/`useToast`
    hooks and `navItemsFor` beside their components. `node_modules`/`dist` gitignored. Note: tsconfig has `erasableSyntaxOnly`
    (no TS param-properties).
  - **Whole-stack:** `docker compose up --build` (repo root) → db/migrate/api/worker/
    scheduler/web. SPA at **http://localhost:5180**, sign in `admin@dataroute.dev` /
    `password123`, or `member@dataroute.dev` / `member123` to exercise the role gate by
    hand. The migrate one-shot seeds both users into **one tenant**, and a demo
    `src.demo_customers` table into the separate **`demo-db`** service (`DATAROUTE_DEMO_DB_URL`;
    point connections at host `demo-db`, db/user/password `demo`/`postgres`/`demo`, schema
    `src`/`dst`).
    Sources never use the control-plane `db` (connectors refuse it).
    Destinations may in this stack, because compose sets `DATAROUTE_ALLOW_CONTROL_PLANE_DESTINATION=true` for the API and the worker — still never the schema holding DataRoute's own tables.
    Dev secrets only.
    `scripts/seed.py` passes `role` **explicitly** — the `User` model
    defaults to `MEMBER`, so omitting it seeded an "admin" with no admin rights, and since
    `/users` requires an admin a fresh DB then had nobody who could promote anyone
    (`tests/api/test_seed.py` is the regression).
  - (`Dockerfile.api` exists — serves `:8000`, verified on arm64.)

## ConfirmDialog renders at the body (2026-10-24)

`ConfirmDialog` rendered where it was opened.
A dialog opened from the pipeline detail head sat inside `.page-head`, so `.page-head button` styled its buttons:
- Delete pipeline's Cancel was 12px text at 28px tall, against 14px at 32px everywhere else;
- the Restart dialog's run picker drew as a primary button.

The Restart dialog got its own portal first, which fixed that one dialog and left the rest. Now `ConfirmDialog` portals itself to `document.body`, and the one-off portal is gone.

Checked by dumping the computed styles of every element in every reachable dialog, at 1280px and 375px, before and after. The dialogs checked:
- pipeline delete from the list and from the detail page;
- restart;
- connection, user and alert channel delete;
- key rotate and revoke.

Only the detail page's Cancel button changed. Every `.modal` rule is rooted at the dialog itself, so nothing depended on where it was mounted.

React events still bubble through the component tree from a portal, so behaviour inside table rows is unchanged.

## Create forms: a dialog when small, a page when large (2026-10-25)

Four pages had three ways of creating: Roles opened its editor below the table, kept the header button and closed with "Close"; Users, Alerts and API keys revealed a form above the table, hid the button and cancelled with "Cancel", and only two of the three had a heading. Connections and pipelines already created on their own pages.

- **Users and alert channels** (three short fields each) are `ConfirmDialog`s with `asForm`, which wraps the content in a real form so Enter in a field confirms. A refused create stays in the dialog with what was typed and the server's reason, as the reset-password and change-URL dialogs already did.
- **Roles and API keys** (20+ permission checkboxes) are pages: `/admin/roles/new`, `/admin/roles/:id` (read-only for a built-in role, the role you hold or one that allows more than yours) and `/admin/api-keys/new`. A modal was rejected for them: the grid scrolled inside the dialog, one Escape threw away the ticking, and a new key's one-time dialog would have stacked on the create dialog. The new key's dialog (`components/NewKeyDialog`, shared with rotation) opens on the new-key page and Done returns to the list, so the secret never travels through router state, which the browser keeps in session history.
- A role is read from `GET /roles`: the built-ins have no row to fetch alone.
- Putting the role picker in a dialog exposed a bug: Escape on an open `Select` also reached the dialog's document listener and closed the dialog with what was typed. `Select` now stops the event while its list is open.

## One thin focus ring (2026-10-25)

The focus ring looked heavier on some controls than others, though every element computed the same 2px outline at 2px offset (measured by tabbing through twelve pages; nothing clipped one). Two other accent rings stacked on it: an open Select added a 3px `--accent-soft` halo, and icon buttons drew a 3px halo on hover and a glow when pressed, which read as a second, thicker focus ring after a click. Both halos are gone (the open Select keeps its `--accent-line` border, the icon button its accent border and glyph), and the ring is now `--focus-ring` 1px at `--focus-offset` 2px, used by `:focus-visible` and the switch. The colour is unchanged and still clears 3:1 (WCAG 1.4.11). At 1px the ring no longer meets WCAG 2.2's Focus Appearance (2.4.13, AAA), which asks for a 2px-thick perimeter; the user chose the thinner ring over that level. Native radios still get a square ring: Chromium ignores `border-radius` on an unstyled radio when it draws the outline.

## UX audit fixes (2026-10-26)

An audit of every page at 375, 1280 and 1920 (dark) and 1280 (light), against the installed UX skills and this repo's own rules, found these, fixed together:

- **API keys at 1280:** the table needed 1098px of 992, so it panned inside its frame and the sticky actions covered Expires. Key prefix and Created by are now `wide-col` (hidden below 1600; phone cards keep them): the name identifies the key and Created by is also the filter. It fits at 1280 and above; at 1024 it still pans, like Pipelines.
- **Access radios** stacked above their labels: `.form label:not(...)` did not exclude `.radio-block`. The same bug the rule's comment already recorded for `.opt` and `.chip`.
- **Plurals:** "Last 1 successful runs" and "0 of the last 1 runs failed". With one run the failure tally is dropped: it only repeated the last run's status beside it.
- **Disabled text fields** looked editable (a read-only role): no rule styled them. They now drop the fill and take `--border`; an inactive control is exempt from 1.4.11's 3:1.
- **The pipelines name filter** had only an accessible name; it now has a visible "Name" label like the other filters.
- **Users:** your own row has no delete, so its Reset password sat out of line; an `.action-slot` holds the delete's room.
- **"Addresses"** (a noun) became "Edit addresses".

Recorded but not changed, as they conflict with this repo's own decisions: 14px body text, 28–36px controls (44px targets), disabled submits with a stated reason, no page cap, drafts saved only by the wizard. Icon-button tooltips on keyboard focus are a separate change (next section).

## Icon-button tooltips and hover colours (2026-10-26)

Icon buttons named what they do only in `title`, which shows on a slow mouse hover and never on keyboard focus or touch, and a disabled Run or Pause said why only there. `components/Tooltip` replaces it:

- It shows on hover and on keyboard focus (`:focus-visible`, so a click does not leave one open), stays while the pointer is on it, and closes on Escape, blur or scroll (WCAG 1.4.13).
- Only one is open at a time: with Run focused by keyboard, hovering Delete showed both.
- The bubble renders at `<body>` with `position: fixed`, above the trigger, below it when there is no room, and clamped to the viewport; the table's scroll frame clipped anything positioned inside it.
- The text is also the trigger's `aria-describedby`, from a hidden copy, so a screen reader hears a disabled button's reason. The bubble is `aria-hidden` so it is not read twice. A disabled button gets no pointer events, so the wrapper (`.has-tip`) takes the hover.
- The ⓘ field tip stays a separate, CSS-only pattern: it is its own trigger, sits beside a label in a form card that never clips it, and holds help text rather than a button's name.
- Still on `title`: the disabled permission checkboxes (`RoleForm`, `ApiKeyNew`) and `.cap` cells. Not changed here.

Every icon button also hovered lime except Delete, so the colour said nothing about the action. Three schemes were mocked in both themes: A, status colours by meaning (run, resume, enable `--ok`; pause `--warn`; disable `--tag-magenta`; restart, test `--info`; edit `--tag-blue`; delete `--danger`); B, a tag ink per button; C, neutral, with only Delete coloured. The user chose A. The colour is one `--act` property per `act-*` class, driving the hover border (55% mixed into `--border`), the glyph and the pressed border; a button with no class keeps `--accent`. The colours only reinforce the icon and the tooltip; none is the sole cue.

## No `title` on cut-off values or ungrantable permissions (2026-10-26)

The follow-up to the icon-button tooltips. Reusing `Tooltip` was the first plan; it fits neither case.

- **Permission checkboxes** (`RoleForm`, `ApiKeyNew`) a user doesn't hold are disabled, and a disabled checkbox can't take focus, so a tip on each reached only the mouse, twenty times over. One line above the grid, shown only when some box is disabled, says why; each disabled box points at it with `aria-describedby`. That is the repo's pattern of a disabled control with a stated reason.
- **Cut-off table values** (`.cap` spans, `.grow` name cells, the pipeline name link, the route cell) are not controls. `Tooltip` opens on keyboard focus, and giving each cell a tab stop would add one per value per row. `FullText` shows the bubble on hover only when the value is actually cut (an element in it has `scrollWidth > clientWidth`), adds no description because the cut is visual and a screen reader already reads the whole value, and wraps no element because a `td` can't take one. Its bubble is `Tooltip`'s, from one hook, so the two cannot drift. Measured in Chromium on 115 values across Pipelines, Users, Runs and Connections at 1280 and 1024: the bubble showed for each of the 22 cut values and for none of the others, and for a name, a run's pipeline, a host and a key name lengthened until cut. A table name has no spaces to wrap at, so the bubble wraps anywhere.
- **Kept as `title`, for a later pass:** about fifteen attributes that hold something the cell doesn't show (exact timestamps, a key's permission list and addresses, the Restricted tag's meaning, an audit event's target id and raw detail). Some of those need visible text rather than a hover.

## The last `title` attributes (2026-10-26)

After the cut-off values, fifteen `title`s still held something the page showed nowhere else. Each now has a place every user reaches, and none renders on any page (swept in Chromium across twelve pages).

- **API keys:** a key's permissions, every allowed address, who made it and when, its exact last use and its expiry date. The key's name opens a read-only details dialog. Lists elsewhere lead from the name to the details; an inline expand was rejected because it moves the row's actions. `ConfirmDialog` gained `info` (one Close button; Escape and the backdrop close it too) instead of a second dialog component. The permissions show in words, and a viewer couldn't load them: `GET /api-keys/permissions` asked for `api_keys:create`. It now asks for `api_keys:view` (see `api.md`).
- **Audit log:** the exact time, the full target id and the whole detail (the row shortens ids). A row opens like a run does, with the runs table's `.row-toggle` and `.run-detail` panel, so there is one way to open a row. The time is to the second with its zone, to match a log line.
- **Run status filter:** each status's meaning was a hover on its option. It is now a second line under the label (`SelectOption.description`). An option's label and note, which a long table name cuts, show through `FullText`, which now keeps the child's own mouse handlers (the option tracks the active row with one).
- **Pipeline's next run:** the exact time sits beside the countdown.
- **The Restricted tag:** its meaning is one line under the table, shown only when a connection is restricted: a tag can't take focus.
- **Alert delivery time:** its title only repeated the visible time to the second. Dropped.

## A sidebar rail from 1024 to 1279px (2026-10-26)

At 1024px the 224px sidebar left tables a 752px frame. Pipelines needed 863, API keys 815 and the audit log 791, so they scrolled inside the frame and the sticky actions covered Last run: a pipeline's status read "Succe" and its time didn't show. The viewport rule allows a table to scroll inside one region, so this was not a breach, but it hid the column people read most.

Three ways were weighed. The drawer up to 1279px was nearly free, but put navigation behind a button on small laptops and iPad landscape. A fade at the frame's edge only signalled the scroll. The user chose a rail: from 1024 to 1279px the sidebar is 56px of icons, which gives the frame 168px back (920 at 1024; every table fits, measured at 1024, 1150 and 1279).

- Each link keeps its name as visually hidden text, and its `Tooltip` shows the name to the right (`side="right"`, so it doesn't cover the icon above). `names` drops the tooltip's description, which would repeat the link's name to a screen reader.
- The brand is its accent square; Light mode and Sign out are icon buttons with tooltips. The organisation name and email are hidden in the rail; they show at 1280 and in the drawer.
- `RAIL_QUERY` in `Layout.tsx` decides the tooltips; its media query in `index.css` decides the layout. They must agree, as `DRAWER_QUERY` does.
- At 1279px the frame is 1159px; at 1280, with the full sidebar, 992, which every table also fits.
- This adds one breakpoint, 1279/1280, beside the existing 640, 1023 and 1600. It belongs to the shell, not to one screen.

## `.row-detail` and stacked lists on a phone (2026-10-26)

- The panel an opened row shows was `.run-detail`; the audit log's rows use it too, so it is `.row-detail`. Earlier records and the run-detail spec keep the old name.
- A plain `.kv` list (the API key dialog, the wizard's summary) set its label in a 140px column, which left a value about 150px at 375 and broke an email mid-word. Up to 640px each row stacks, its label muted above its value. The details card on a pipeline's page already stacked and is unchanged; an earlier note said it shared the problem, which was wrong.

## Cloud credentials on the Organisation page (2026-10-26)

- The page opens for `organisation:update` or `cloud_credentials:view` (`RequirePermission` and the nav's `needs` take a list), and shows the name and the credentials each only to whoever may use them.
- A credential is created and edited on its own page under Organisation: its access roles make the form too large for a dialog.
- The form first put each field's hint inside its `<label>`, which made the hint part of the field's name ("Directory (tenant) ID The Microsoft Entra directory…"). Hints are ⓘ tips, as on the connection form; the tip's markup moved from `ConnectionForm` into `components/FieldTip`, used by both.
- The test and spinner icons moved from the Connections page into `components/TestIcons`, which both lists use.
- Found while testing, not fixed here: in a column of row actions, a tooltip opens over the button in the row above (rows are 40px apart; the bubble sits 6px above its 28px button and covers about 20px of the one above), and since the bubble stays open under the pointer (WCAG 1.4.13), a click meant for that button lands on the bubble. It affects every list with row actions. Fixed in the next section.

## Tooltips let clicks through (2026-10-26)

- The bubble is `pointer-events: none`, so a click on the part of a button it covers reaches that button. The e2e spec `a tooltip never takes a click meant for the button under it` failed before the change: `elementFromPoint` at the overlap returned the bubble, not the Run button above.
- It stays hoverable (WCAG 1.4.13) by position instead of by its own mouse events: while a bubble opened by the pointer is open, a document `mousemove` cancels the 100ms close while the pointer is inside the bubble's box, and starts it once the pointer is over neither the bubble nor its anchor. A close already pending is not restarted, so moving on doesn't postpone it.
- A bubble opened by keyboard focus ignores the pointer; before, any mouse movement off it would have started its close.
- With the pointer on the bubble over another tip's button, that button's tip opens and this one closes, since one is open at a time. That is the button the pointer is on and the one a click reaches.

## Copying a new API key says so in the dialog (2026-10-26)

- Reported by the user: Copy in the new-key dialog (create and rotate) gave no sign the key was copied. The key was on the clipboard, and a "Key copied" toast was shown, but under the dialog's backdrop: both sit at `z-index: 100`, and the backdrop is portaled after the toast stack, so `elementFromPoint` at the toast's centre returned `.modal-backdrop`.
- The dialog now says it beside the button: Copy reads "Copied", and a `role="status"` line below says "Key copied to the clipboard." (or how to copy by hand when the clipboard refuses). A screen reader hears it there; a toast outside an `aria-modal` dialog is outside what it reads.
- The status line keeps its height while empty and the button is wide enough for "Copied", so nothing moves when it fills.
- Not changed here: any other toast raised while a dialog is open was hidden the same way. Fixed in "Toasts above dialogs" below.

## Sign in with a cloud credential on the connection form (2026-10-26)

- A connector whose catalog entry lists `cloud_sign_in` gets a **Sign in with** choice under Credentials: a password, or a cloud credential picked from `GET /connections/cloud-credentials` (only those the user may give a connection, of the clouds the connector takes). With a credential, the password field is hidden and nothing secret is sent.
- Editing a connection keeps its credential selected even when the user may not give it to a connection: keeping it is allowed while no setting changes, and the server answers 403 if one does.
- The cloud's requirement (Azure's host suffix and role name, RDS's `rds_iam` user) shows as visible text once a credential is picked; SSL's shows on the choice itself.
- With no credential the user may use, the choice is disabled and says so.
- Found while testing: a `Select` near the bottom of a long form opened and closed at once. A click on a trigger out of view scrolls it in first; that scroll's event arrives a frame later, after the list opened, and the list closed on any scroll. It now closes on a scroll only when the trigger moved. This affected every `Select` a click had to scroll to, not only this one.

## The form hides what a credential replaces (2026-10-26)

- With **Sign in with: Cloud credential**, the form hides the connector's `cloud_replaces` (Postgres's password; Azure SQL's user and password) and never sends them. With a password, those that aren't secrets are marked required, though the schema doesn't list them.
- What each cloud needs is the connector's `cloud_needs` from the catalog, shown once a credential is picked; the per-cloud text that was in the SPA, which only fitted Postgres, is gone.

## Toasts above dialogs, and e2e locators without CSS (2026-10-26)

- Toasts were at `z-index: 100`, the same as the dialog backdrop, which is portaled after them, so a toast raised while a dialog was open showed under the backdrop, dimmed and unclickable. Deleting a cloud credential a connection uses does that: the dialog stays open and the 409 is a toast. The e2e spec found `elementFromPoint` at the toast's centre outside it before the change. Toasts are now at 300, above the backdrop (100) and the `Select` list and tooltips (200).
- Found, not changed: dialogs report a refused action two ways. Pipeline delete, restart, run cancel, roles, alerts and the API key limits show it in the dialog's own `error`; connection delete and cloud credential delete raise a toast and leave the dialog open, and the users, alerts and API key list actions raise a toast too (whether each leaves its dialog open wasn't checked). Both are visible now; one way would be better. Done in "Refusals stay in the dialog" below.
- The e2e specs found elements by CSS class or id in eight places, against the locator rule:
  - the secret field (`#cc-secret`) is now found by its exact label (a password field has no `textbox` role);
  - the sidebar by its `complementary` landmark;
  - the table rows and scroll frame by the `table` role and its parent;
  - the focus start by the status text;
  - the disabled Run button is hovered itself, with `force` (it fails Playwright's hover checks, but the real pointer lands on it and its tooltip shows), not its wrapper (`locator('..')`).
- The tooltip bubble is `aria-hidden` on purpose: its text is already the trigger's description, from a hidden copy, so a screen reader hearing both would hear it twice. With no role to find it by, it has `data-testid="tooltip"`, as the dialog backdrop has `modal-backdrop`.
- Left as they are: attribute locators that aren't classes, `[data-label=…]` (the card label is what the phone spec tests) and `input[value=…]` (asserting a key is nowhere on the page).

## Refusals stay in the dialog (2026-10-26)

- A dialog's refused action is now reported one way: the dialog stays open, busy while the request runs, and shows the server's reason in its `error`, as pipeline delete, restart and run cancel already did.
- Moved to it: connection delete and cloud credential delete (they stayed open and raised a toast, which was hidden under the backdrop until toasts went above it), API key revoke (stayed open, toast), and user and alert channel delete (they closed before the request, so a refusal arrived as a toast after the dialog had gone). Their successes are still toasts, raised once the dialog has closed.
- `ConfirmDialog`'s `error` is now `role="alert"`. It was a plain paragraph, so a screen reader heard nothing when a refusal appeared; the toast it replaces was an alert, so without this the move would have taken the announcement away. Every dialog's error gets it, the create and edit ones included.
- No toast is raised while a dialog is open any more, so the e2e check that one shows above the backdrop now checks the refusal inside the dialog instead. The toasts' `z-index` stays above every layer.

## Settings forms fill the page (2026-10-26)

- Asked for by the user: the connection form was a fixed 460px column on any screen. The connection and cloud credential forms (`.form-page`, the user chose both, so the two settings forms stay alike) now fill the page width and lay their fields in a grid of columns at least 320px wide and at most three, which shrinks to the one stacked column a phone shows.
- Measured: three 511px columns at 1920px, two 459px columns at 1280px and two of 423px at 1024px, one column at 700px and below; no page overflow at any of them.
- At most three, the user's choice: unlimited columns put a connection's host and database six fields apart on a 2560px screen.
- At least 320px: at 260px a 36-character directory or client id was cut off in the cloud credential form, and the Host and Port pair ran Port into the next column (a pair now shrinks inside its column, `min-width: 0`).
- A section heading, a choice laid out across the form (an enum's radios, Sign in with, the access choice), a note and the actions each take a whole row, so a section starts on its own. A row of radios keeps the stacked width (`--w-form`): across a wide form SSL mode's six options sat 300px apart.
- The role boxes under "Admins and the roles ticked" (`.access-roles`, both forms) were one per row at every width, so a deployment with many roles made the form very tall. Asked for by the user, they flow into as many columns of at least 220px as fit: with 23 roles, six columns and 160px at 1920px, three and 304px at 1280px, one column on a phone. A note or error under them takes a whole row.
- `--w-form` stays for the other single-column forms (dialogs, the organisation name); `docs/decisions/design-system.md`'s "a form is 460px" no longer covers these two.
- The cloud credential form listed its role boxes after both radios, so they read as part of "Everyone who can create connections", though they belong to "Admins and the roles ticked" above it (its first choice; the connection form puts that choice second, so its boxes followed it already). They are now right under it.


## A source that can follow only some columns, and a sign-in that isn't a password (2026-10-26)

- Azure Blob Storage reads a folder of files, which can be read incrementally only by when each file changed (`_file_modified_at`; `docs/decisions/engine-data.md`). The schema answer's `cursor_columns` lists the columns a source can follow (null: any). The wizard and the edit form offer only those in the cursor picker, and with just one, it is the cursor without being picked: a picker with one choice that must still be clicked is busywork. It is derived in render (`cursor`), as the defaults are; `cursorColumn` stays what the user picked.
- The edit form clears a saved cursor the source can't follow, as it clears one the table no longer has, with a notice saying which columns it can follow.
- **Sign in with**'s first choice was always "Password". Blob Storage's other sign-in is a SAS token, so the choice is named by the title of the secret the credential replaces (`cloud_replaces`): Password for Postgres and Azure SQL, SAS token for Blob Storage. Its hint is now the same for both ("Entered here and stored encrypted."), since "the user's own password" isn't true of a SAS.

## The primary key is a wizard step of its own (2026-10-26)

- Reported by the user: on the Behavior step the primary-key table had half of the 960px card (443px), so a table with long column names or types scrolled sideways even on a 1920px screen. The Route step's column preview was capped at 460px and scrolled too. Measured with a table of 37-character column names and `timestamp without time zone` types: it needs 628px.
- First built, then dropped: the wizard filling the page, with the option cards and Route's fields kept at form width and the tables beside them taking the rest. It fixed the width, but the user asked whether the key needs to share a page with the read and write options at all. It doesn't: every write mode needs a key and the server checks it at pre-flight, whatever the strategy. The user chose a step of its own on the 960px card.
- The steps are now Route → Columns & key → Behavior → Schedule & review. The key step shows the table's columns with their types and the key boxes, with the whole card (912px inside it), so the measured table fits without scrolling. The Route step no longer lists the columns: they were shown twice, there and beside the key. The key comes before Behavior because the write modes are described in terms of it ("Upsert on the primary key").
- The cursor picker stays on Behavior: it is chosen with INCREMENTAL, and needs only the column names the wizard already has.
- The edit form shows everything on one page, so `KeyStep` sits under the behavior options there, at the card's width, rather than beside them.
- The column table's last column (Type) now takes the spare width. Spread evenly, the spare width put a wide gap between the boxes and the names. It isn't a `.grow` column, which cuts its value short: this table scrolls when it must, rather than hide a type. The `col-table` never had a `.grow` column.
- A wizard draft saved in a browser tab before this change and reopened at `?step=3` now opens on Behavior rather than Schedule & review; drafts live only in `sessionStorage`.

## A folder's file settings on the wizard's Route step (2026-10-27)

- The user's call: a folder's file format and CSV settings are the pipeline's, not the connection's (the engine side is in `docs/decisions/engine-data.md`). They sit on the Route step under the table, because the next step's columns are read with them.
- `ReadOptionFields` renders the source's `read_schema` as the connection form renders `config_schema`: a choice as a row of radios, yes or no as a switch, text as an input, each with its tip. `x-when` hides the CSV settings for Parquet and JSON Lines, and the custom delimiter until "Another character" is picked. Hidden settings are never sent.
- The first answer comes from the server: asked with no settings, the schema endpoint reads the folder with the format most of its files have and returns the settings it used (`read_options`), which the form shows as chosen. Only what the user changes is state (`readOptionsEdit`), kept in the draft. A change resets the key and cursor, as a new table does, and reads the columns again, latest-wins. An unfinished setting (no custom delimiter yet) holds Next with its reason and asks for no columns.
- In the wizard's 960px card a three-choice radio row spread its options 300px apart, as SSL mode's did on the connection form, so radio rows there keep `--w-form` too. The one-character custom delimiter was a 900px field; `input.short` makes it 72px.
- The edit form shows the saved settings in words under the route ("File format: CSV · Delimiter: Semicolon (;) · …") and reads the columns with them. It never sends them: the server keeps them, and refuses a change.
- Lint: the React Compiler's `preserve-manual-memoization` refused `supportedRead`'s `useMemo` once the connector's `read_schema` was passed to helpers in render (it can't see they only read it). The memo only kept the empty fallback stable, so it is now a module-level `NO_STRATEGIES` array and no memo. `PipelineEditForm.tsx` kept its memo until 2026-10-27, when it took the same constant.

## A table that can't be read incrementally (2026-10-27)

- A Delta table with deletion vectors or column mapping can be read only whole (the engine side is in `docs/decisions/engine-data.md`, "Delta tables in Blob Storage"). Since "Delta INCREMENTAL follows a column" (2026-10-27), an empty list means a table with no column that orders. Its schema says so with `cursor_columns: []`, beside `null` for any column and a list for those columns only. This needed no new field.
- The wizard and the edit form treat that as one more reason in `readReason`, so `INCREMENTAL` is hidden like any other invalid option. The wizard's read-strategy correction also moves off it, since the schema arrives after the strategy may have been chosen. The edit form clears a saved cursor and says the table "can no longer be read incrementally", which blocks Save until another read strategy is picked. Before, an empty list would have read "can be read incrementally only by , …".


## US English (2026-10-28)

- **Asked for:** the user read "organisation" as a misspelling. It was British English, used throughout on purpose (the rule said "organisation" on screen), but mixed: the wizard's step was "Behavior". The user chose US English everywhere, stored names included, over changing the screen alone (which would leave code and screen disagreeing) or one word (which would keep the mix).
- **What changed:** every user-facing word (organization, behavior, color, canceled, gray, center, honor, labeled…) in the SPA, the API's messages and the guide, and the code's own names and comments: `PATCH /organization`, the permission `organization:update`, the run status `CANCELED`, the audit action `organization.update`, the files `api/organization.py` and `pages/Organization.tsx`, the run-outcome metric label `canceled`.
- **Stored names** move in migration 0027: canceled runs' status (`RunStatus` is a non-native Enum, so a `CANCELLED` row would fail to load under the new code), the permission in custom roles (built-in roles are code, and keys can never hold it), and the organization audit events' action and target type, so the log keeps naming them. It runs both ways.
- **Kept:** "cancellation" (the US spelling too), `aria-labelledby` (an HTML attribute), the decision records, the specs, the changelog and the applied migrations, which record what was written then.
- **Breaking:** API clients and scripts that call `/organisation`, compare a run's status with `CANCELLED`, or a dashboard on `dataroute_runs_finished_total{outcome="cancelled"}`.

## A place joined as its connector says (2026-10-28)

- **Asked for:** the route showed a Delta table as `lake.my orders`. A container and its folder were joined with the `.` every connector used. But `.` is part of a folder name, and the path is `lake/sales/orders`.
- **Where the separator comes from:**
  - The connector declares it (`namespace_separator`: `.` by default, `/` for Blob Storage's source and destination).
  - The API publishes it on the catalog's `namespace` and on each pipeline's `reads_from`/`writes_to`.
  - The SPA joins with it (`lib/target.ts:placeText`), so where a pipeline reads and writes stays the server's answer.
  - The wizard's route header, its "already writes" blocker and the suggested pipeline name use the same join, as do the pipelines list, the detail page, the edit form and the drop-table confirmation.
- **Found while checking it:**
  - **The duplicate-target check went blind.** The wizard asked for a destination's namespaces, then the pipelines already writing it, in one `try`. When listing the namespaces failed (a destination that couldn't be reached), the writers were never fetched, so the check said nothing. The server still refuses the duplicate on create (409).
  - **The fix:** the two requests are now separate (`loadDestination`). The writers come from the control plane and never depend on reaching the destination.
  - **No pointless listing:** a namespace the connection fixes, on a destination that can't create one, isn't listed at all, since the list could only fail. That was the red "Could not list namespaces" line on a Delta connection with a container.
- **Wording:** a taken place is named in the destination's own words ("already writes this folder. Choose another folder or container."), from its `target_schema` title.

## A page fetches only what its role may see (2026-11-03)

- **What happened:** issue #138, from the 2026-10-28 full-stack review. Pages called list endpoints that their route's permission doesn't imply, to look up names:
  - the Overview (no guard, the landing page) called runs, totals, pipelines and connections;
  - a pipeline's page called connections, its edit form too;
  - the Runs page called pipelines.

  A role valid under `IMPLIES` (`{pipelines:view, runs:view}`, or `{audit:view}` alone) saw "Couldn't load" banners and 8-character id prefixes where names belong, the Overview up to four of them.
- **The fix:**
  - **Names come with the object:** a pipeline carries `source_connection_name` and `destination_connection_name` beside its connectors, and a run its `pipeline_name`. The SPA displays them and lists nothing to find them. A connection's name is shown to someone who may view the pipeline but not the connection: it is a label, as the connector key already shown there is, never a setting or a secret.
  - **Everything else waits for `can`:**
    - The Overview fetches and shows each section only for its permission. Without `runs:view` it says there is nothing to monitor, since `pipelines:view` implies `runs:view`.
    - The Runs page offers its pipeline filter only with `pipelines:view`, and a run's pipeline links to its page only then.
    - A pipeline's page lists connections only for someone with `connections:update`, and links an end to its edit page only when that connection is `usable`. A restricted one's edit page refused the save.
- **Not done:**
  - The edit form still read the table's columns through the schema route, which needs `connections:use`, which `pipelines:update` doesn't imply: #177, fixed in the section below.
  - ApiKeyNew already lists connections only with `connections:view`.

## The connections list in each connector's own words (2026-11-03)

- **What happened:** issue #139, from the 2026-10-28 full-stack review. The Connections list:
  - showed the stored connector key (`azureblob`), as did the wizard's connection pickers;
  - read the server as `host` or `server` and the namespace as `schema` for every connector, so a Blob Storage connection (`account`, `container`) showed dashes in both, under a header that said "Schema";
  - tagged a source lime and a destination gray, in lowercase;
  - let a long name wrap where other lists cut it.
- **The fix:**
  - **Where it points is the server's answer.** A connection carries `server`, its connector's first `database_settings` value (the host, as `database_of` already takes it), and `namespace`, the value under its connector's `namespace_key`, each null when unset. No list reads `config` for them.
  - **In the connector's own words.** The namespace column is headed by each listed connector's `namespace_label`, joined when they differ ("Schema / Container"). A product name comes from the catalog's `display_name` (`lib/connectors.ts`), in the list and the wizard's pickers.
  - **Roles:** in words (Source, Destination), in one neutral tag. They are equal, and lime is for signal only.
  - **Long names:** in `FullText`. A name that isn't a link (a connection the user can't edit) is cut by the same rule as a linked one (`.name-cell .name-text`).
- **An unset namespace still shows a dash,** not the connector's default (`public`, `dbo`): the list says what the connection sets.

## CDC is offered only for a table that has a change feed (2026-11-03)

- **What happened:** issue #108. Since #102, Blob Storage lists `CDC` among its source's strategies, since a Delta table's change data feed can be read. The wizard therefore offered CDC for every Blob folder, CSV, Parquet and JSON Lines included, and only pre-flight refused it. The Behavior step's rule is that an invalid option is hidden, not refused afterwards.
- **The fix:** the schema answer says, per table, what the catalog can't: `cdc` (`SourceSchema.cdc`), false for a folder of files, which `AzureBlobSource._schema_of` builds. A Delta table's schema keeps the default, true. The wizard and the edit form hide `CDC` on it (`noCdc` in `readReason`), as they hide `INCREMENTAL` on an empty `cursor_columns`, and the wizard's correction moves a selected `CDC` off such a table.
- **Not the issue's first proposal:** that was to hide CDC in the SPA unless the read options' `file_format` was `delta`. That would have put a connector's rule into the SPA, which displays the server's answer and never re-derives it. The flag costs nothing: the source already knows, from the read that lists the columns, whether it read a Delta table.

## The edit form for a role that can't read the source (2026-11-03)

- **What happened:** issue #177, found fixing #138. The edit form reads the table's columns for its key and cursor pickers through the schema route, which needs `connections:use`. Its page needs only `pipelines:update`, which doesn't imply it. So a custom role holding one and not the other got a load error for the columns. Built-in roles hold both.
- **What the server allows:** a behavior edit (`PATCH /pipelines/{id}`) needs only `pipelines:update`, plus the connection's access list (`require_use` checks `can_use`, never the permission), and doesn't connect to the source. The issue first said otherwise and was corrected on its thread. So the role may change every setting, but can't see the columns to choose a key or cursor from.
- **The decision (2026-11-03): the form only, no permission changes.**
  - **Columns:** without `connections:use` the form asks for none.
  - **Key:** it shows as saved, read-only.
  - **Cursor:** the picker offers only the saved cursor.
  - **Said once:** one visible line says why.
  - **Read strategy:** stays as saved too (Copilot's review of #179). Without the schema no other strategy can be checked: CDC needs a change feed (`cdc`), INCREMENTAL a cursor. A switch to CDC on a folder of files was offered and saved, and the next run failed.
  - **Everything else** can change, as the server lets it: write mode, delete strategy, type change, name and schedule.
- **Not chosen:**
  - Making a behavior edit need `connections:use`, which would take edits away from such roles.
  - Making `pipelines:update` imply `connections:use`, which would change what a custom role grants.
- **A pick made before the schema answered (Copilot's reviews of #179):**
  - **First:** CDC chosen before the schema came back stayed selected after `cdc: false` hid it, and Save sent it. A correction moved it back once the schema arrived.
  - **Then:** that still let a pick be saved before the schema arrived, or after it failed to load.
  - **Now (`schemaKnown`):** until the schema has loaded, the form offers only the saved strategy, as for a role that can't read it, and the correction is gone. A saved strategy the schema rules out, CDC on a folder of files that the old edit form allowed, gets a notice saying why, and Save refuses it.


## Smaller page inconsistencies, fixed (2026-11-04)

Issue #143, items 5 to 7.

- **Overview counts runs in flight with `isActive`** (`lib/runs.ts`), the one list of stages, where it had its own literal list.
- **Organization:** "New cloud credential" sat in the page head, above the name form it has nothing to do with. It moved to the cloud credentials section's own heading (`.section-head`, a heading row with its action), and the name form got its section title, "Organization name". The access-role names fetch was `.catch(() => {})`: a failure showed role ids with no word. It has its own error slot now, beside the credentials'.
- **New user** asks for the initial password twice, as Reset password does (`newPasswordReady`, `newPasswordNote`), and the email field has `maxLength` 320, the column's and `schemas.Email`'s.

## Pages keep their heading while they load or fail (2026-11-04)

Issue #140, from the 2026-10-28 full-stack review.

- **Was:** the edit pages and the pipeline page answered a failed load with a bare `<p className="error">` and loading with `<div className="muted">Loading…</div>`, with no `page-head` and no `h1` (only the pipeline page's error kept a breadcrumb), against "every page has exactly one h1".
- **Now:** one component, `components/PageState`, heads a page that hasn't loaded, or couldn't, with its section alone (`Pipelines`, `Connections`, `Roles`, `Organization`), linked back, and shows the error or "Loading…" under it. `Breadcrumb` now links any crumb that has a page, the last one included, which only a section-only trail uses.
- **Forms wait for what they are built from:** New role, New connection and New API key rendered their form at once, a permission grid with no boxes or a connector picker with none, and kept it under the error when the catalog failed. They show "Loading…" until it arrives, and the error alone if it doesn't. The connection and role edit pages wait for their catalogs as well as the object. New API key was not named in the issue; it had the same fault.
- **Breadcrumbs: two shapes, one rule,** decided rather than changed. The issue counted three shapes. The pipeline and connection edit pages live at `/…/:id/edit` and end with the action (`Edit`); the role and cloud credential pages live at `/…/:id`, the object's own page, which is read-only for a built-in role or without the update permission, so they are `Section / Object`, as the pipeline page is. An `Edit` crumb on them would have depended on permissions. A connection's crumb isn't linked because it has no page of its own (#137 proposes one).
- **Two loading styles, kept:** the app shell's `.loading` fills the viewport before any layout exists; a page's "Loading…" sits in its place in the layout (`muted`). They are two jobs.

## Lists render alike (2026-11-04)

Issues #141 and #142, from the 2026-10-28 full-stack review.

- **Row actions are icon buttons everywhere.** Alert channels (Send test, Turn on or off, Change URL), API keys (Edit addresses, Rotate) and users (Reset password) had text buttons beside an icon Delete, so their rows were taller and wider in the sticky actions cell. They follow the existing "Icon buttons" rule now: a `Tooltip` for the short label or the reason it is disabled (a turned-off channel's test: "Turn the channel on to send a test"), an `act-*` hover, and an `aria-label` naming the object (Reset password lacked one). The icons more than one screen uses (disable, enable, edit, restart, key) moved to `components/ActionIcons.tsx`. Rotate takes the restart icon: a new secret for the same key.
- **Name cells: one rule for rows that open something.** The whole row opens it (`tr.clickable`, the actions cell stopping the click), and the name is its link, or a `button.link` when it opens a dialog. Cloud credentials (a link, but no clickable row) and API keys (a button, no clickable row) follow it now. Users and alert channels open nothing, so their names stay text.
- **`FullText` placement, decided rather than changed:** it wraps the element that is cut. In a plain name cell that is the `.grow` `td`; in a name cell with an icon (pipelines, connections) it is the link inside. The issue counted these as two placements; they are one rule for two cell shapes.
- **A deleted pipeline's sent alert isn't linked.** Deliveries outlive their pipelines, and the link opened "Couldn't load this pipeline". `/alerts/deliveries` returns `pipeline_exists` (one query per page), and the table shows the name alone when it is false.
- **One empty state** (`components/EmptyRow`): a title, what it means, and for a filtered list a way out. Runs, sent alerts and the audit log used a one-line muted cell. Pipelines' name filter gained its "Clear filter".
- **Counts and times:** the runs table's counts use `toLocaleString()`, as every other count does, and both expanded rows (runs, audit events) give the time through `lib/runs.ts:exactWhen` (the date, the time to the second, the zone).
- **Section titles are `h2.label`**, so heading navigation reaches "Run history" and "Sent alerts", not only the chart titles inside them.

## `outline: none` only where code focuses (2026-11-05)

Issue #105, from the 2026-10-27 audit.

- **Was:** `web/CLAUDE.md` said "never `outline: none`", while `index.css` set it on three elements: the main content area (the skip link's target), the wizard's step heading (focused on each step for screen readers) and the dialog itself. Each is `tabindex="-1"`: code focuses it, the user can't tab to it, and none is a control. The decision record (UX-04, above) had only ever forbidden it "on controls", so the code matched the decision and the rule overstated it.
- **Decided with the user:** reword the rule and enforce it. It now reads "never `outline: none` on a control: only on an element code focuses and the user can't (`tabindex="-1"`)". Stylelint refuses `outline` and `outline-style` set to `none` or `0` everywhere (`declaration-property-value-disallowed-list`), and the three carry the project's exception comment, each saying why. The check flagged exactly those three when it was added, so a fourth needs its own stated reason.
- **Not chosen:** removing the three. Each would then show the focus ring whenever code moves focus to it: on every wizard step change and every dialog opening.

## The sidebar's links in sections (2026-11-07)

- **Why:** #167. The sidebar was one run of up to ten links, so an admin saw the everyday pages and the ones that manage who can do what with nothing between them.
- **Sections**, as recommended in the issue and accepted by the user: Overview stands alone at the top, then Data (Pipelines, Connections, Runs), Monitoring (Alerts, Audit log), Access (Users, Roles, API keys) and Settings (Organization). Audit log went under Monitoring rather than Access: it is read to find out what happened, beside the alerts, not to change who may do what.
- **Built from `navItemsFor`'s output** (`navSectionsFor`), so permissions decide the links as before, and a section with none of its links left is dropped, heading and all: an empty heading would name pages the user can't open. A member sees Overview and Data only. `NAV` is in section order now, so `navItemsFor`'s order is the menu's.
- **Not heading elements.** Each section is a `<ul>` named by its heading through `aria-labelledby`, and the heading is a `div`. As `h2`s, four sidebar headings would come before every page's `h1` in heading navigation, against "exactly one `h1`, page sections `h2`". A screen reader announces the list's name and size instead ("Data, list, 3 items"). Links keep their names, so the e2e specs that find them by role and name are unchanged.
- **Look:** a heading is `--fs-sm` in `--muted` at `--fw-medium`, quieter than a link (`--fs-base`, `--text-2`, medium), aligned with the links' icons; sections are `--space-4` apart.
- **Rail:** the heading is visually hidden like a link's label, never removed, and every section after the first starts with a `--border` divider, the same token as the lines under the brand and above the account actions. Over the honeycomb bloom at the top the divider is faint, as the brand's line is; the larger gap still sets the sections apart.
- **Height:** the headings add about 130px. At 1440 × 900 an admin's nav is 492px tall. The nav now scrolls on its own (`overflow-y: auto`, `min-height: 0`) when the window is short, so the account actions below stay in view: at 640px tall the links scroll and Sign out stays put. Before, nothing scrolled, and the full list happened to fit.
- **Screenshots:** every guide shot showing the sidebar was retaken (`npm run screenshots`); the sign-in shot changed only by antialiasing and was kept.

## The Catalog page (2026-11-08)

- **Pattern:** a split pane. The tree on the left browses, the pane on the right shows the chosen level without leaving the page. Each node has two buttons: its name, which chooses and opens it, and a chevron, which only opens or closes it. Up and Down move between the names, Right and Left open and close.
- **Each level is read when it opens** and kept for the visit; a failure stays on its node (`role="alert"`), and the rest of the tree works. Opening it again reads it again.
- **Labels:** the server's `dataroute` and `pipeline`, through `tableMark`. "No pipeline" only when `pipelines_shown`; otherwise "DataRoute table".
- **Narrow:** below 1024px the tree stacks above the pane. Choosing a table there scrolls the pane into view; choosing a connection or schema doesn't, since it opens in the tree, where the user is.
- **Headings:** the chosen node is the pane's card title (`h2`); its sections (Columns, Tables DataRoute writes here) are `h2.label`.
- **Copilot's review of #218:** a restricted connection's "Tables DataRoute writes here" now loads (from the control plane, not through the connection); a table's pane keeps the neutral "DataRoute table" mark when pipelines aren't shown; the pipeline's facts are keyed by its id, so going back to a table already described never shows the other table's pipeline.
- **Its third review:** a level opened by its chevron and then chosen while it loaded was asked for twice, and an older failure could land on a newer answer. A level loading or loaded isn't asked for again; one that failed is (`inFlightOrLoaded`), and so are a connection's targets.
- **Its fifth review:** the name button opens a node as well as choosing it, so it carries `aria-expanded` too, as the chevron does; a node that can't open (a restricted connection) carries none.
- **Its second review:** "Only the first tables found are listed" sits outside the node's list, so a listing cut short says so when the filter or an empty answer leaves nothing in it.
- **Allow nulls:** a table's columns say whether each allows nulls in the databases' own word, under **Allow nulls**, with a check for yes and nothing shown for no (a visually hidden "No" for assistive tech). The first version said "Empty values: Allowed / Not allowed", the wording the run details use for a schema change; in a catalog of database tables the user wanted the convention people read in database tools.

## The Catalog's tree ends at tables (2026-11-09)

- **Why:** the user, after using it: a table opened to its columns in the tree, which cluttered it, and the details pane lists them anyway with their type, nulls and key.
- **What:** a table is a leaf, a name button only (no chevron, no `aria-expanded`); choosing it shows its details. `.tree-leaf` went with the column rows.


## The Data flow page (2026-11-09)

#212: where data moves, from the tables pipelines read, through the pipelines, to the tables they write.

- **Its own page under Monitoring,** not an Overview section: it needs room, and the Overview stays a glance. It needs `pipelines:view`, which implies `runs:view`; the route (`GET /flow`) asks for both.
- **Rows moved** are the rows read by successful runs (`records_extracted`), counted as the record totals count them (`api/runs.py:_stats`): a failed run's count is partial and its retry reads the rows again. A full load reads its whole table on every run, so its count stays high when nothing changed; the note above the diagram says so. Runs are placed in the window by `queued_at`, the column retention purges by and `ix_pipeline_runs_tenant_queued` covers.
- **Window:** the last 24 hours by default, 7 or 30 days offered. When the run history kept starts inside the window (retention, or a young deployment), the server says so (`history_from`) and the page says rows moved before then may be missing.
- **Scale:** first connection to connection, one line per pair; a connection chosen (`?connection=`) shows its source tables, its pipelines and its destination tables. A flat diagram of every table and pipeline grows without bound.
- **No loops:** always fixed columns: what is read, (the pipelines,) what is written. A connection or table that is both read and written is a card on each side. One connection that is both a source and a destination, as the demo's is, was a loop onto itself, and two pipelines copying opposite ways one at the table level. A chain of pipelines (#213) is left to that issue.
- **A lineage diagram, not a Sankey.** The first version was a Recharts Sankey, each line as wide as its rows. The user rejected its layout, its line widths and its look: what they had in mind was a lineage diagram, as data tools draw one. The Sankey's width also misled at both ends: one busy pipeline made a slab that said little, a pipeline that moved nothing needed a minimum width to be seen at all, and a lone line filled the chart. Its nodes had to be drawn by hand to reach them from the keyboard (its `accessibilityLayer` makes the whole SVG one tab stop), and its labels were cut to fit. Now rows are written on the cards, every line is the same width, and the cards are HTML.
- **Cards are HTML, lines are drawn:** a connection is a button, a pipeline's name a link (the whole card opens it, as a list row does), a table text; names wrap, never cut. The lines are an `aria-hidden` SVG behind the cards, from the right edge of one card to the left of the next, measured from the layout after it renders and again whenever the diagram's size changes (`ResizeObserver`). Each column is a list named by its heading. It isn't a chart, so it doesn't use Recharts; the chart rules on a legend, a table and color still hold.
- **Order:** the first column in name order, each next one by the mean place of the cards it is joined to, so lines cross as little as one pass makes them.
- **Following a path:** pointing at or focusing a card lights it and everything upstream and downstream of it (`pathOf`), never its siblings: `--highlight` on the cards, the lines in `--text`.
- **Focus on a level change:** the button pressed is gone, so focus goes to the card's heading, which names the new level (`tabindex="-1"`, as the wizard's step heading).
- **Words before color:** a pipeline's status is said on its card (`standing`: Disabled, Paused, then its last run); a failing one also has a `--danger` edge and dashed `--danger` lines, and a connection says how many of its pipelines are failing. The legend names both kinds of line.
- **Phones:** below 640px the table shows open instead of the diagram: its columns of cards can't sit side by side at 375px.
- **Copilot's review of #222:** a table's identity is its side, connection, namespace and name kept apart (`tableKey`), never the joined text, which `sales` + `orders.archive` and `sales.orders` + `archive` share; the lines are redrawn when any card changes size, not only the diagram, since a card in a shorter column can grow without changing the diagram's height; an answer for another window is never shown under the chosen window's name, so a failed request leaves none rather than the last one mislabeled; and the page follows a run in flight (`usePolling`), as every page showing one does.
- **Its second review:** the API reads each pipeline's latest run before its totals, so a run that finishes between the two reads shows as still running and is counted on the next poll, rather than shown finished with its rows missing and the polling stopped. Where the totals start is the oldest run retention doesn't keep whatever its age (`_history_from`, on `retention._protected_runs`): an idle pipeline's latest run, kept for good, said nothing about whether the window had been purged. Reading `DATAROUTE_RUN_RETENTION_DAYS` instead would have made it a setting the API needs too, another for operators to set on both. A queued run says Queued, not Running: nothing moves until a worker claims it. The table opens while loading and when there are no pipelines, the only places those are said. The cards are ordered in one pass over the links.
- **Its third review:** where retention stopped isn't where the totals start: an idle pipeline's latest run, older than that, is kept and counted. The field is `history_from`, and the page says the history kept starts there, besides each pipeline's latest run, and that rows moved before then may be missing. The path walk uses neighbor lists built in one pass over the links. **Declined:** making table cards focusable so the keyboard can light a shared table's path. A table card does nothing, so it would be a tab stop per table with no action, for a visual aid; a shared table lights up with any pipeline that reads or writes it, which the keyboard reaches, and the table lists every relation.

## The Data flow diagram's depth (2026-11-09)

- **Why:** the user, after using it: the diagram felt flat, its cards the same color as the panel behind them.
- **Canvas:** the diagram is an inset canvas below its cards, as the page is below a card: `--canvas`, the page background in the dark theme and `--surface-2` in the light (white cards on the near-white page didn't stand out), with a faint dot grid in `--border-strong`. The cards keep `--surface`, `--border-container` and `--shadow-sm`.
- **Kinds of card:** each card's kind is in a small tinted square (`.lineage-icon`, `--surface-3`): the connector's glyph for a connection or table, a pipeline glyph for a pipeline. A pipeline's card is edged in its status's color, the same as its status dot (`tone-*`), and still says the status in words; a connection's is red only while one of its pipelines is failing.
- **Direction:** a line starts at a dot on the card it leaves and ends in an arrowhead at the card it reaches, SVG markers colored as the line (plain, failing, lit, both), so direction doesn't rest on left-to-right alone.
- **Not done:** line widths by rows moved (the Sankey's encoding, which the user rejected), offered as three steps for the connections view and left out until asked for.

## The folder picker (2026-11-10)

- **Why:** see `engine-data.md`, "Blob Storage folders are listed a level at a time": a container's folders no longer come as one list, so a `Select` can't hold them.
- **`components/FolderPicker`:** a text field (`role="combobox"`) with a Select's chevron as a button. Nothing is asked of the source until the list is opened (the button, or ArrowDown), as the user asked; it then lists the level the typed path is in, the name begun narrowing it, 250 ms after the last key. Choosing a folder opens its level; **Read …** takes the folder; **Back to …** goes up. Leaving the field, or Enter with the list closed, takes the path as typed, without its outer slashes, and Enter never submits the wizard's form. Requests are latest-wins.
- **A typed path isn't checked against a listing:** the columns request that follows is the check, as for any stream, and a folder with nothing to read shows no columns.
- **A folder a pipeline reads is noted, not disabled** ("Read by …"), unlike a table in the `Select`: one folder feeds several pipelines by **File names containing**, which the disabled option had made impossible to set up in the wizard, and a typed path would pass it anyway.
- **`useAnchoredList`:** the list's placement and dismissal moved out of `Select` unchanged, so the two share it.
- **Checked:** in the running app against a stubbed `/stream-folders` (no storage account here), at 1280px in the dark theme. Not checked with a screen reader.
- **Review of #236 (Copilot):** a typed path was trimmed of spaces, which Storage keeps (`sales ` and `sales` are two folders), so leaving the field moved a browsed choice to another folder; only the outer slashes go now.
- **The same review:** with `*` chosen, opening the list asked for folders starting with `*` and showed none, nor `*` itself. The picker doesn't know a source's word for everything until a level names it (`whole`), so a top-level search that equals it is asked again as the top.
- **Its second round:** an answer that arrived after the list was closed, or the picker gone, was still followed by the picker's second request for the top; its `load` is the wizard's, whose shared ticket then dropped a newly chosen source's table list, left loading. A closed or unmounted picker now asks nothing more.
- **The same round:** choosing the source or container already chosen clears the wizard's folder without remounting the picker, which kept showing the old path while Next refused the empty choice. The field now follows a `value` changed from outside (state adjusted in render, not an effect).
- **After the merge (Copilot's last review of #236):** the wizard asks for its connections and the connector catalog together, and a source chosen before the catalog answered was treated as one with a plain table list: a Blob Storage source got the old 50,000-name listing and no picker, and a source with a schema to choose first got its default's tables. The source selector is now disabled until the catalog has loaded.

## The wizard waits for the table's columns (2026-11-12)

- **Found in** the project review (#274), by trace. The draft restores the key, the cursor and the columns left out; the columns themselves are read again after a reload. Until they were, and for good if that read failed, the wizard's column list was empty, `columnsChoice([], ['ssn'], …)` answered "every column", and Create was enabled: a pipeline made in that window copied the column the user had left out, with nothing saying the choice was dropped.
- **The same reload ran pre-flight too early.** Its effect ran once, on the first commit at the last step, before the connector catalog or the columns had arrived: it checked the default namespace, the default target and no column list, and never ran again, so "Pre-flight passed" could sit over a pipeline it hadn't checked.
- **Now** the wizard keeps whether the columns have been read (`schemaState`: none, loading, loaded, failed). Every step past Route is blocked until they are, with the reason under the button as for any other blocker; the last two steps also refuse a key naming a column the table doesn't have. Pre-flight runs when the connections, the catalog and the columns are all in hand.
- **And again when what it sends changes** (review of #345). The pipelines already writing the destination arrive apart from the columns and can move the default target (`orders` to `sales_orders`), and a strategy can auto-correct, both after pre-flight has run: its answer then sat over a pipeline it hadn't checked. The effect follows the request's body as text (`preflightKey`), and an answer is kept with the key it answered and shown only while they match, so nothing is cleared in an effect.
- **Blocked in place, not sent back.** Capping the step at Columns & key until the columns arrive would move a reloading user off the step they were on for the length of one request.
- **The key step says which** (#284): "Loading columns…", "The columns could not be read" with Try again, or "Nothing to read here" for a table or folder with no columns. It was a "Primary key — Required" label over nothing in all three cases, with a dead Next.
- **The edit form is unchanged:** it passes no state, and reads its columns before it shows the step.
- **Tested** in `Wizard.test.tsx` by mounting at `?step=4` and `?step=2` with a draft and holding or failing the schema request. Not run in a browser.

## Each wizard request has its own error (2026-11-12)

- **Found in** the project review (#275): the wizard kept one `error` for every load and cleared it only when Create was pressed. Source A's failed table list stayed above the form on every step after source B was picked and worked, and while B's tables loaded the route step showed nothing, because a list with an error shows no "Loading…": the frozen look that line exists to prevent. The rule that each of a page's requests has its own error slot was already written; the wizard predated it.
- **Now** `useErrorSlots`, a slot per request (connections, connectors, options, namespaces, streams, schema, destination, create). A request clears its own slot when it starts, and choosing a source, a namespace or a destination clears the slots of what hung off the old choice, including for requests that never start (a namespace still to choose). Only the streams slot reaches the route step's list.
- **Wording:** these used `String(e)`, so the banner read "Error: Could not connect…". They use `errorMessage`, as the rest of the app does; so does the folder picker.

## Create once, both ends wait for the catalog, and a draft is its maker's (2026-11-12)

Three small faults of the wizard from the project review (#280), each by trace.

- **Create had no busy state.** A double-click on a slow connection sent two `POST /pipelines`: the second was refused onto a wizard already gone, or made a second pipeline where the destination declares no target to collide on. The button is now disabled and reads "Creating…" while the request is out, and a ref refuses a second call before the first render.
- **Only the source waited for the connector catalog.** With a restored draft that had a table and no destination, a destination picked before the catalog answered was loaded as a connector that declares nothing: no taken tables and no schemas were fetched, nothing asked again, and Next was allowed (the server still refused at create). The flag is `catalogReady` now and gates both pickers.
- **A draft outlived the session that made it.** Only Create and Cancel cleared it, so after a sign-out or an expired session the next person to sign in in that tab was handed the last one's pipeline name, schedule and table. The draft is stored with its maker's user id and loaded only for them.
- **Keyed, not cleared on sign-out:** the suggested fix was to clear it at logout and in the 401 handler. That also throws it away for the same person signing back in after a session expired mid-wizard, which is the case the draft is for.
- **An unowned draft is dropped:** one written before this change is not restored.

## The destination fields: a create field that stays, and a table name that can be emptied (2026-11-12)

Two faults in `TargetFields` from the project review (#307), by trace.

- **The create field hid itself by comparing names.** "Create a schema…" showed its name field while `adding` was set and the typed name differed from the chosen schema. Typing `public_staging` with `public` chosen passes through `public`: the field and its button unmounted on the sixth character, focus was lost, and choosing "Create a schema…" again did nothing, since `adding` was already true. After one schema was created the same comparison kept the field from opening for a second. The only creatable destinations (Postgres, SQL Server) both have a default schema, so a name beginning with the chosen one is the ordinary case. The field now closes when the create succeeds, and clears its name.
- **Empty meant "the default" for the table's name.** The record above weighs that for the route's defaults; it didn't weigh typing. Deleting the last character of `orders` brought `orders` back under the caret, so typing `customers` after it gave `orderscustomers`, the field's placeholder could never show, and "Give the destination table a name." was unreachable. What the user typed is now `null` until they type: an emptied field stays empty and blocks Next with that sentence. A change of route still resets it to the default.
- **The schema field is unchanged:** it is a select, with nothing to empty.
- **In the draft** the table is `string | null`, so a reload keeps an emptied field empty.

## The Behavior step: named groups, and a row cap that holds Next (2026-11-12)

- **From the project review (#310).** "Read strategy", "Write mode", "Delete handling" and "If a column's type changes" were plain `div`s beside their radios, so a screen reader announced "MERGE, radio button, 1 of 3" with no word for which question it answered, and two of the groups offer values that read alike. Each is a `fieldset` with a `legend` now, as the app's other radio sets are (`RestartPipeline`, `CloudCredentialForm`). The same component is the edit form's.
- **Spacing kept:** measured in Chromium against the old markup with the app's stylesheet: label, cards and the next group sit where they did (`fieldset.option-group`).
- **Rows per run.** A value that isn't a cap (0, a number past 2,147,483,647) was shown but not applied, with its message only on blur; the wizard still held the earlier cap, and clicking Next blurred and navigated in one gesture, so the review step showed a cap no longer in the field. The field now tells its parent at once (`onRowCapInvalid`) and the wizard's blocker refuses Next with the reason. Letters in a number field arrive as an empty value, which read as "no cap" and cleared one already set: `validity.badInput` is taken as invalid.
- **The hold goes with the field** (review of #345). Back and Next, or a change of read strategy and back, bring the field back showing the cap in state, a valid one, while the wizard still held Next on the text that had gone. The field clears the hold when it unmounts.
- **The limit is written with `en-US` grouping,** as everywhere else; it followed the browser's locale.
- **Not done:** the edit form doesn't take `onRowCapInvalid`; it shows the message on blur as before and saves the cap last applied.

## The Behavior step says what isn't offered (2026-11-12)

- **From the project review (#311).** Options that don't apply are hidden, not disabled, on purpose. The wizard builds a sentence for each ("this table has no change feed to read", "destination doesn't support REPLACE") and showed it only in the Next button's blocker when the selected value was invalid, which the auto-correct effects make rare. Someone who came for CDC saw it absent and nothing said whether that was the table, the connector or their other choices.
- **Now** one muted line under each group lists what isn't offered and why: "Not offered here: CDC (this table has no change feed to read)." The options stay hidden, so the rule stands.

## A field's tip can be put away and hovered, and a chosen preset says so (2026-11-12)

- **Found in** the second review pass (#318), the first two by reading, the third from the browsers' default placeholder color; nothing was rendered then or now.
- **The field tip** was shown by CSS alone on hover and focus of its button: it could not be dismissed without moving the pointer or focus, and moving the pointer onto it hid it (WCAG 1.4.13). Escape now puts it away until the pointer or focus leaves (`FieldTip`, a capture-phase listener that stops the key, so a dialog behind it stays open), and it stays while the pointer is on it or crossing the gap to it. Not rebuilt on `useBubble`: the tip's text must stay in the page as the field's `aria-describedby` target, where the bubble is a portal hidden from assistive tech.
- **A chosen schedule preset** was marked by color only. It has `aria-pressed` and a check.
- **A textarea's placeholder** takes `--muted`, as an input's does.
- **Third review of #357 (Copilot), confirmed in Chromium:** the bridge covered only the gap above the field, and the tip's button sits inside the field's label line, a pixel below it: moving the pointer from the button up to the tip closed it. The tip is 78 to 112px, the old bridge reached 120px, the button starts at 121px. The bridge now spans the gap and the label line, and the same pointer path keeps the tip open at every step.

## A dialog taller than the window scrolls inside itself (2026-11-12)

- **Found in** the second review pass (#315), from the CSS; nothing was rendered. `.modal-backdrop` is fixed and centers the dialog, and neither it nor `.modal` had `overflow` or a `max-height`: a dialog taller than the window had its title above it and its buttons below, with nothing to scroll. A phone in landscape, a confirmation naming many pipelines, or 400% zoom reaches that.
- **Now** `.modal` has `max-height: 100%` and scrolls, and `.modal-actions` is sticky at its bottom edge on the dialog's own fill, so the buttons stay in reach while the content scrolls under them.
- **Measured** in Chromium, a dialog of 40 lines in an 800 by 360 window: the dialog spans 24 to 336px, its actions sit at 263 to 335px at every scroll position, and its last line ends above them. A dialog that fits is spaced as before.
- **Third review of #357 (Copilot), confirmed in Chromium:** a field focused by Tab could stop behind the sticky actions, which the browser counts as inside the scrollport. In an 800 by 360 window three fields ended at 273, 305 and 335px behind actions that start at 263px. `.modal` now has `scroll-padding-bottom` of the actions' height, and the same three end at 263px or above.
- **Fourth review of #357 (Copilot), confirmed in Chromium:** with the actions pinned, pressing one from the top of a tall dialog left a refusal, which sits at the end of the content, off screen: at 1,449px in an 800 by 360 window. `ConfirmDialog` scrolls its refusal into view when it arrives; there it lands at 247 to 263px, directly above the actions.

## What scrolls into view stops below the top bar (2026-11-12)

- **Found in** the second review pass (#320): `index.css` had no `scroll-padding` or `scroll-margin`. Below 1024px the top bar is sticky, and the browser aligns what it scrolls into view to the page's edge, under the bar: the Catalog's pane when a table is chosen (`scrollIntoView({ block: 'start' })`), a control focused while tabbing back up a page (WCAG 2.4.11), the skip link's target.
- **Now** the bar has a height token, `--topbar-h` (48px; it was its padding and content, about 45px), and in the drawer layout `html` has `scroll-padding-top` of that plus `--space-2`.
- **Measured** in Chromium at 800px wide: the bar is 0 to 48px, and a pane scrolled to with `block: 'start'` lands at 56px. At 1280px, where there is no top bar, it lands at 0.

## A failed request's reason is announced and comes into view (2026-11-12)

- **Found in** the project review (#276), by reading; nothing rendered. 36 of the 49 `className="error…"` paragraphs had no role. A wrong password was visible but silent. A failed save on the connection form showed its reason above the first field, off screen from the Save button at the bottom of a form taller than a laptop's window: the button flipped back from "Saving…" and nothing else happened.
- **Now** one component, `components/ErrorText`, renders every such reason: `role="alert"`, and scrolled into view (`block: 'nearest'`, so not at all when already visible) when it appears and when its text changes. 35 paragraphs became it, the page-load error on every list page and `PageState` among them. With the top bar's `scroll-padding-top` it stops below the bar.
- **Left as a paragraph:** the edit form's caution about changing a primary key (`error small`), which is a warning shown with the choice, not a request's outcome.
- **Scrolled into view, not moved beside the actions** as `ConfirmDialog` has it: the forms differ in where their actions sit, and one behavior covers all of them. Not checked with a screen reader (#246 covers that).
- **Second review of #357 (Copilot):** the role form passes its error to its delete confirmation as well as showing it, so a refused delete was a second alert behind the dialog and scrolled the page under it. The form's own is hidden while the confirmation is open. No other page shows one error in both places.

## A button that can't be used keeps its place in the tab order (2026-11-12)

- **Found in** the second review pass (#309), the first two by tracing, the third from how touch browsers make up mouse events; not run on a device, then or now.
- **The reason a button is disabled** lived in its `Tooltip`, on a button with native `disabled`, which takes no focus: Run and Pause on a disabled pipeline, a test on a turned-off alert channel, Delete on a role users hold. A sighted keyboard user, or anyone on touch, never saw why. The same conclusion was reached for checkboxes earlier (`lib/roles.ts`).
- **Now** `Tooltip` takes `reason`. With one, the button is `aria-disabled`, not `disabled`: it stays focusable, its click does nothing, the bubble and the description are the reason, and a tap shows it. Native `disabled` stays for a button that is only busy. `DeleteButton` passes its own `reason` through.
- **A bubble opened by keyboard focus** closed when the pointer crossed its button and left. Focus is tracked apart from the pointer, and a pointer leaving does nothing while the button is focused.
- **On touch,** the tap that opened a dialog also opened the bubble, above the dialog's backdrop. Acting on the button now puts its bubble away. Opening on hover only for a mouse pointer, the issue's other suggestion, was not done: it needs pointer events the tests don't fire.
- **Second review of #357 (Copilot):** the 45% opacity that dims such a button dimmed its focus outline with it, to about 1.9:1 in the light theme, and now that the button takes focus that outline is its only indicator. Focused, the button is drawn at full opacity; Copilot's figure was not recomputed here.

## A route change titles the page and moves focus to it (2026-11-12)

- **Found in** the second review pass (#308): `document.title` appeared nowhere, so every tab, history entry and bookmark read "Ferryman" (WCAG 2.4.2), and nothing moved focus or was announced when a menu link replaced the page. In the drawer the chosen link was hidden as it closed, so focus fell to the document. And only a link's click closed the drawer: the browser's Back changed the page behind it, still inert.
- **Now** `Layout` titles the page from the menu, "Runs · Ferryman", by the longest link its path starts with, so `/pipelines/new` is Pipelines. A page chosen from the menu takes focus on `main#main`, once the drawer has closed. The drawer is open on the path it was opened on (`openOn`), so any change of path closes it without an effect.
- **Not per object:** a pipeline's own page is titled "Pipelines", not by its name. The name arrives with the page's data, after the route has changed; taking the title from the page's `h1` was the issue's other suggestion and would need each page to report it.
- **Not checked** with a screen reader (#246), nor in a browser: the test asserts the title and `document.activeElement` under jsdom.

## The sidebar shows the version the deployment runs (2026-11-12)

- **Asked for** 2026-11-12: the build's version somewhere in the UI, the sidebar or the background.
- **Where:** the foot of the sidebar, after the account actions, as "Ferryman 0.23.0" in the muted mono the email uses. Not the background: `web/CLAUDE.md` allows no background patterns but the sign-in page's water, and text behind content is neither readable nor selectable for a bug report. Hidden in the 56px rail, as the organization and email are; shown in the full sidebar and the drawer.
- **From the API:** `/me` and the login answer carry `version`, which is `ferryman.VERSION`. The SPA holds no copy, since the version lives only in `engine/pyproject.toml`, and building one into the web image would be a second place for it. Only someone signed in is told it; the sign-in page shows none.
- **It is the API's version.** During a rolling upgrade a new web image can show an older API's number until the API is replaced; the product has one version, so they agree once the deployment settles.
- **Not retaken:** the guide's screenshots that show the sidebar. They come from `npm run screenshots` against a fresh stack, which wasn't available where this was written.
- **Review of #357 (Copilot), three faults in the above.** Kept as "open on this path", the drawer opened again by itself when Forward returned to that path, made the page inert and took focus; it is a plain open state again, closed as a new path renders. The focus on `main` ran when the drawer closed, which is before the router's transition shows the new page, so it landed on the page being left and nothing followed; it now waits until the link's own path is the one shown, and is dropped if the link led elsewhere. And the sign-in form kept the last section's title after sign-out, since the shell unmounts on the same path; the title is reset when it does.
- **Tested** under jsdom for Back and Forward and for the unmount. The transition's timing is not: `MemoryRouter` in the tests renders at once.

## Blocked storage no longer leaves the page blank (2026-11-13)

- **Found in** the project review (#278), from the code path; that the read throws depends on the browser (site data blocked, a sandboxed frame) and was not tried, then or now. `theme.ts` read and wrote `localStorage` unguarded, and `main.tsx` reads the theme before it renders: a throw there left nothing on the page. `wizard/draft.ts` already guards the same case.
- **Now** both calls are guarded. Without storage the theme is dark, and a change lasts until the page reloads.
- **Not decided here:** whether a first visit should follow `prefers-color-scheme`, which the issue raised. It is still always dark.

## Overview shows no count it hasn't loaded (2026-11-13)

- **Found in** the project review (#277), by reading. The page stood empty lists in for its runs and pipelines while their requests were out, and the metric strip counted those: on a slow API, or while `/runs` failed, it read Pipelines 0 "configured", Succeeded 0 and Failed 0 "no runs yet" beside the "could not load" banner. An operator read "0 failed" on a page that had not loaded. The lists rule already said: the empty state only after an empty answer.
- **Now** each count is "—" until its list has answered, as `RecordTotals` shows a missing total, and its caption says "loading…" or, after its error, "not loaded".

## An open list is no taller than the room it has (2026-11-13)

- **Found in** the project review (#281), by arithmetic against the CSS; nothing rendered, then or now. `useAnchoredList` chose only whether a `Select`'s or a `FolderPicker`'s list goes below or above its control, never how tall it may be: on a 500px window with the control 240px down, the list flipped above at its fixed 260px, its first 24px above the window where no scrolling reaches.
- **Now** the hook returns a `maxHeight`: the room on the chosen side less a margin, at most 260px, at least one row.
- **Not changed:** a `FolderPicker` still moves from below to above when its rows arrive, since the side is chosen from the row count.
- **Tested** under jsdom with the control's place stubbed, not in a browser.

## Three small layout faults (2026-11-13)

- **Found in** the second review pass (#322), the first by arithmetic, the others unrendered.
- **The permission tiles** needed a 280px column, wider than their card below about 346px, so the page scrolled sideways. `minmax(min(100%, 280px), 1fr)`, as the sibling grids have. Measured in Chromium at 320px: the grid is 41 to 279px inside a card of 16 to 304px, and the page doesn't overflow.
- **A long email** in the sidebar's footer ran past its edge: the footer aligns to the start, so `.who` was as wide as its content and its `min-width: 0` had nothing to act on. It stretches to the footer now. Measured with an 80-character address: 20 to 203px inside a 224px sidebar, cut with an ellipsis, and shown whole on hover (`FullText`).
- **A fractional width** such as 1023.5px matched neither `max-width: 1023px` nor `min-width: 1024px`, and got the wide sidebar at a drawer's width; the same at 1279/1280. The queries are ranges now, `(width < 1024px)` and `(1024px <= width < 1280px)`, in the CSS and in `DRAWER_QUERY`, `RAIL_QUERY` and the Catalog's `NARROW_QUERY`. Chromium parses and matches them; a fractional viewport itself could not be set in the harness, so that case is reasoned.

## The restart dialog offers a past run only from a list on screen (2026-11-13)

- **Found in** the second review pass (#312), by reading. The dialog kept the run chosen the last time it was open: on reopening, "A past run" could be chosen and Restart pressed for that run before this opening's list arrived, or after it failed, with no run named on screen. A failed load showed as the dialog's own error, where a restart's refusal goes, and only closing and reopening tried again.
- **Now** opening clears the run with the list. "A past run" is disabled until a list with a run in it has arrived, and says "Loading past runs…" or that they could not be loaded; Restart needs that list too. The load's failure has its own line under the choice, with "Try again". Restarting from the beginning stays on offer throughout.
- **Tested** under jsdom: reopening while the list is out, and a failed load followed by a retry.

## The pipeline edit form says why Save is disabled, and is a form (2026-11-13)

- **Found in** the project review (#279), by reading. Save went dim with no reason: an emptied name, a cursor the table lost or a retry wait past the limit each disabled it, and the form is long enough that the cause can be a screen away. Its root was a `div` and Save a plain button, so Enter in a field did nothing, against the rule every other form follows.
- **Now** the first unmet requirement is written under the actions and linked to Save with `aria-describedby`, as the wizard's `blocker` does, and the root is a `<form noValidate>` with a submit button. A submit while something is unmet, or while a save is out, does nothing: Enter submits a form whatever its button's state.
- **Not changed:** the wizard itself is still not a `<form>`; its Next and Create are steps, and Enter there is a separate decision.
- **Tested** under jsdom: the reason for an empty name, a submit refused while it stands, and a submit that saves.

## Role and cloud credential forms: separate errors, stated reasons, and boxes that say what moved (2026-11-13)

- **Found in** the second review pass (#314), by reading.
- **One error slot** in `RoleForm` served the save and the delete confirmation: the dialog opened already showing a failed save's reason, and a refused delete stayed on the form after Cancel as if the save had failed. The delete has its own, cleared each time the dialog opens, as `PipelineActions` has. This replaces the hiding of the form's error while the dialog is open, from the review of #357: the form's error is now only ever the save's.
- **Read-only without a reason:** someone with `roles:view` but not `roles:update` got every field disabled and no sentence. "You can see this role but not change it.", the fourth locked reason, worded as the credential form's.
- **Disabled submits** now say what is missing, under the actions and linked with `aria-describedby`, as the wizard and the pipeline edit form do: the role's name; the credential's name, then its first empty required field, then its secret. Required fields carry the mark `ConnectionForm` uses, inside the label and hidden from its accessible name, and `required`.
- **Boxes that move by themselves:** ticking a permission ticks what it needs, and unticking one unticks what needs it, with nothing said. A `role="status"` line under the grid now names them ("Also unticked: Edit pipelines, Delete pipelines, which need “See pipelines”."), built by `lib/roles.ts:alsoMoved` from the same before and after sets. Re-ticking still doesn't bring the others back; the line is what tells the user they went.
- **Tested** under jsdom. Not heard through a screen reader.

## Data flow: a phone without the diagram's words, a table that stays open, and a note the keyboard can follow (2026-11-13)

- **Found in** the second review pass (#313). The first and third by reading; that the table closed itself was not run then, and has not been run in a browser now.
- **On a phone** the diagram is replaced by the table, but the legend still explained its lines and the note still said to point at or focus a card and to choose a connection. Both are left out there. A connection's view could be reached only by a link made on a wider screen: a phone now has a Connection list beside Window, setting the same `?connection=` the cards do. Only a phone has it; elsewhere the cards are the way in.
- **"View as table"** was only ever forced open (a phone, loading, no pipelines) and otherwise left to the browser, so a table opened to read numbers lost its `open` when a change of window finished loading. The user's choice is state now, read from the `toggle` event, and the table is forced open only while there is no diagram. The event also fires for a change the page made, so only a state differing from what was rendered is taken as the user's.
- **A table's card** takes no focus, yet the note said to focus a card. The note is reworded for a connection's view: "Point at a card, or focus a pipeline, to follow its lines." Making the card a button was the other fix; it stays text, as `LineageDiagram`'s test records, since pinning a path would be a new control for a highlight the table below already makes unnecessary.
- **Tested** under jsdom, the toggle with a synthetic event. Not in a browser, and not on a phone.

## Review of #360 (Copilot): a status line that is there before it speaks, and a theme read from the page (2026-11-13)

- **The permission line** (#314) was rendered only once it had something to say. A `role="status"` that arrives already holding its text is not reliably announced, so the first cascade, and each one after a tick that moved nothing, could still pass in silence. The element is always on the page now, empty until a tick moves other boxes. Not heard through a screen reader.
- **The theme without storage** (#278) was read as dark every time. `Layout` remounts after a sign-in, so with the page switched to light the sidebar offered "Light mode" and its first click changed nothing. Without storage the theme is now read from the document, which is dark only until it is changed.

## Drift from the web rules, cleared (2026-11-14)

- **Found in** the project review (#282), each by reading, grouped as #143 was.
- **Glyphs as icons.** The toast's Dismiss was `×` and the wizard's pre-flight line began `✓` or `✕`. Both are inline SVG now (`CloseIcon` and `CheckIcon` in `ActionIcons`), and the pre-flight line says "Pre-flight passed" or "Pre-flight failed: …" in words. That line had no role, though its answer arrives after the step opens: it is a `role="status"` that is on the page, empty, from the start, for the reason the review of #360 gave for the permission line. While empty it is taken out of the card's flow, never `display: none`, which would remove it from the accessibility tree.
- **The wizard read a connection's namespace from `config`** to decide whether one must be chosen, whether it is locked, and whether to list namespaces. It reads the server's `namespace` now. One answer serves both ends of a connection that is a source and a destination: every connector names the setting alike for both roles (`schema`, `container`, `database`), which the engine's rule that the roles differ only in wording keeps true. A connector that broke that would need a per-role field from the server first.
- **A table's "Loading…" depended on other requests.** Runs, Users and Alerts passed their tables the page's combined error, so the filter's failed pipelines request, or the other table's, left bare headers. Each table reads its own slot. API keys, which the issue also names, has one request and so one slot: nothing to change there.
- **Wording:** the connection delete dialog said to "delete or repoint those pipelines", and a pipeline's route can't be changed; it says to delete them. A run of an hour or more read "183m 12s"; it reads "3h 3m". A queued retry gave its next attempt as a time of day, which misreads on a run from another day; it gives the day too.
- **Enter in a dialog's field:** Reset password and Change webhook URL took input without `asForm`. They have it, as New user and New channel do.
- **Names:** the wizard's hint under the destination ("Target table = source table…") sat inside the `<label>`, so it was part of the select's accessible name; it sits beside it. The connector filter, shown past eight connectors, had a placeholder and no name; it has an `aria-label`.
- **Seen and left, outside this issue:** the API's own refusal to drop a table other pipelines write says "Delete or repoint them" (`api/pipelines.py`), the same fault in the engine's wording.

## Numbers and dates are US English in every browser (2026-11-14)

- **Found** while answering a review of #362: under a non-English locale six tests of formatted numbers failed. The tests were right to expect English; the code was not consistent. Six places formatted numbers as `en-US` and five, with the compact axis format, followed the browser's language, so a German browser showed "1.234.567" in one column and "1,234,567" in the next. Dates followed the browser everywhere ("26. Juli, 9:00"), beside English words.
- **Now** every number and date is formatted as `en-US`, the product's one language. A date still shows in the viewer's own time zone; only its words and order are fixed.
- **Tests** build their expected values the same way, so the suite passes under `LANG=de_DE.UTF-8` and `TZ=Asia/Tokyo` as it does in CI.
- **Not decided here:** a 24-hour clock for those who use one. The interface has one language, and this follows it.

## A run's id and error can be copied (2026-11-14)

- **Asked for in** the project review (#291): triage ends with the run's id in a log search or its error in a ticket, and both were select-by-hand in the expanded row.
- **Now** the expanded row has "Copy run id" and, for a run with an error, "Copy error", which copies the whole message, traceback included, whether or not Details is open. The outcome is said beside them in a `role="status"` that is there from the start, as the new key dialog says its own; a refused copy says to select and copy by hand.
- **Text buttons, not icons:** they sit in the detail panel, not among a row's actions, and "Copy" alone would not say which.
- **Not shared with the key dialog:** it has one button welded to its field and a status line of its own height; two uses did not make a component.

## A pipeline's page says which columns it copies and how it reads its files (2026-11-14)

- **Asked for in** the project review (#286). The copied columns (#210) and a folder's file settings were on the edit form alone, which needs `pipelines:update`: someone with `pipelines:view` could not answer "why is this column missing in the destination?" or "which files does this read?".
- **Columns:** a tile says "Every column" or "12 chosen", and a line under the details names the chosen ones. The issue asked for "12 of 15" with the left-out ones listed. That needs the table's columns, which means connecting to the source with `connections:use`; the page has only what the pipeline carries, so it lists what is copied and says the rest is left out.
- **File settings:** the line the edit form renders, with the editable settings too (how new files are found), since this page changes none of them. The words come from the source connector's `read_schema`, so the page asks for the connector catalog, and only for a pipeline that has such settings.
- **No API change**, as the issue expected.

## Filters and the page live in the address (2026-11-14)

- **Asked for in** the project review (#285). Runs, a pipeline's run history and the Audit log held their filters and page in state: filter Runs to Failed, open a run's pipeline, press Back, and the filter and page were gone; a filtered view could not be bookmarked or sent to a colleague.
- **Now** they are search params, through one hook (`lib/listParams.ts:useListParams`): `page` and `size` for the paging, and each page's own keys (`status` and `pipeline` on Runs, `status` on a pipeline's page, `area` on the Audit log).
- **A default is never written**, so the plain address is the plain list, and an address someone edits by hand is forgiving: only a whole number from 1 is a page, and only an offered size a size.
- **A change replaces the history entry.** Pushing one made Back step through every filter tried before it left the list.
- **One `set` per change.** A filter change and its return to the first page are one update: two calls in a row each start from the address as it was, and the second undid the first.
- **Not moved:** Data flow and API keys keep their own search-param code, which predates the hook and has no paging.

## The Catalog can be refreshed and searched (2026-11-14)

- **Asked for in** the project review (#289). A level was read once and never again, so a table a run had just made showed only after a reload of the page, which also lost the open tree; finding a table by name meant opening every schema; and past a cut listing ("Only the first tables found are listed") a table could not be reached at all.
- **Refresh:** the pane's heading has a Refresh button for the chosen level: a connection's namespaces and what Ferryman writes there, a namespace's tables, or a table's columns. The tree stays open.
- **A name filter** ("Table name contains") narrows the tables already read, in the tree and in the namespace's table, without a request. It is not written to the address: it filters what happens to be loaded.
- **Past a cut listing** the same field offers "Search all of <namespace> for names starting with …". That asks the server (`GET /connections/{id}/tables?prefix=`) and adds what it finds to the listing, which stays marked as cut. It is the start of the name, not any part of it: a Delta container is listed by prefix, which is what lets the search reach past the limit; a substring would mean listing everything.
- **In the engine** `list_tables` takes a `prefix`. Only the Delta destination ever cuts a listing (50,000 files), and it narrows the listing itself. Postgres and SQL Server never cut; they filter their one query's rows, so the route answers alike for every connector.
- **Tested** on Postgres and the Azurite emulator; the SQL Server assertion runs only in CI.

## More list filters (2026-11-14)

- **Asked for in** the project review (#290).
- **Pipelines** filter by how a pipeline stands (Failing, Running, Paused, Disabled: the Data flow page's `standing`, so "failing" means one thing on both) and by a connection it uses, beside the name. All three are in the address, which is what the connections list's count links to (`?connection=`). Filtered in the browser: the list is whole already. Sorting by last run, which the issue mentions in passing, is not done.
- **Connections and Users** filter by name and by email, through one `NameFilter` the pipelines list now uses too. The Users filter's visible word is "User": "Email" is the name of the field in the New user dialog.
- **Audit log:** a Who filter and a From/To range of days, sent to the server. A day is the viewer's own: From is the instant it starts, To the instant the next day starts, since the server's end is exclusive. A target that still has a page is a link (the server's `target_exists`), for someone who may open that page.
- **Download CSV** saves every event the filters match, not the page on screen, read 200 at a time, the newest 10,000 at most, and says how many it saved. A cell a spreadsheet would run as a formula is led by an apostrophe, and the file starts with a byte-order mark so a spreadsheet reads it as UTF-8. Checked in Chromium under the web image's content security policy: a download from a `blob:` URL is saved and refused by nothing.
- **Alerts:** the sent alerts filter by status (Not delivered, Pending, Sent), asked of the server since the list is paged, with its paging in the address. A listed delivery that is pending is followed as a run in flight is (`usePolling`), and the polling stops once none is. It is asked about every 15 seconds, not a run's three: a send to a webhook that is down waits out a backoff of up to about an hour, and nothing on its row moves in between.

## The pipelines list sorts from its column headings (2026-11-14)

- **Asked for** after #290, which noted the list "can't be sorted by last run": column headings, not a separate sort control.
- **Now** Name, Read, Write and Last run are buttons in their headings (`components/SortHeader`). The first press sorts names from A and the last run from the newest, the second reverses it, the third puts back the order the server gave. `aria-sort` on the heading says the order; an arrow shows it. The sort is in the address with the filters.
- **A pipeline that never ran is last** in both directions of Last run: "oldest first" is about runs, and it has none.
- **Not Route or Schedule:** a route is two places and a schedule a sentence; neither has one order a reader would expect.
- **Not the Runs table.** It is paged by the server, so sorting it here would reorder the ten rows on screen and read as the whole history in order. Sorting it needs a parameter on the API.

## Times follow the viewer's own clock (2026-11-14)

- **Follows from** making dates US English in every browser, earlier the same day: that also gave every viewer a 12-hour clock, so someone on a 24-hour one read "9:46 PM" and converted each time.
- **Now** the words and order stay US English ("Oct 12"), and the hour style is the viewer's own, read once from the browser's settings (`lib/clock.ts:VIEWER_CLOCK`): "Oct 12, 21:46" or "Oct 12, 9:46 PM". The interface has one language; which clock a person reads is not a matter of language.
- **Tested** with the clock set each way, in a row's time, an exact time and a chart axis, and the suite passes under `LANG=de_DE.UTF-8` with `TZ=Asia/Kolkata`.

## A pipeline's left-out columns, compared with the source on request (2026-11-14)

- **Completes #286**, which asked for "12 of 15" with the left-out columns listed; the page listed only what is copied, since the pipeline carries nothing else.
- **Now** the line naming the copied columns has "Compare with the source", for someone who may use connections. It reads the table's columns through the source connection and says how many of them are copied, which are left out, and which chosen columns the source no longer has.
- **On request, never as the page opens:** it connects to the source database. A page many people open and that polls while a run is in flight would otherwise open a connection each time.
- **The answer is a status line** that is on the page before it has anything to say; a failure to read the source shows there too, and the rest of the page is unaffected.

## Review of #364 (Copilot): six faults in the bucket's own work (2026-11-14)

- **The CSV could save a row twice.** It paged a newest-first list by offset, so an event recorded while it ran pushed every later page down by one. The range now ends just after the newest event of the first page (`lib/audit.ts:justAfter`, to the API's microsecond, which a `Date` can't hold) for every later page: the log only grows, so that set no longer moves. No route or parameter was added.
- **`/pipelines?status=__proto__` crashed the page:** the address's value was looked up on an object and called. Only a filter the page offers is applied (`Object.hasOwn`), as the sort key already was.
- **Refresh could put an older answer over a newer one.** It skipped the guard that a level being read is not asked for again. A refresh of a level in flight is ignored now, for namespaces, tables, a table and the targets.
- **"Compare with the source" compared with saved columns.** Sent with the pipeline's id, a folder answers with the columns its last run saved, not what it holds now; the id is no longer sent. A folder's answer can also come from a sample of its files, and a chosen column only other files have was reported as "no longer in the source": a sampled answer says so, and says the column is "not in the files sampled".
- **The comparison was offered through a connection the viewer may not use.** `connections:use` is not enough for a restricted one, so the button always failed. The page asks for the source connection and offers the comparison only on the server's `usable`, and only for a pipeline that names its columns.

## Review of #364 (Copilot), second pass: a page too large to count, and sorting on a phone (2026-11-14)

- **`?page=` with more digits than a number holds** passed the check for a whole number, and its offset was written "1e+22", which the API refuses: the list failed to load where a bad page is meant to be the first page. A page is taken only while its offset is still an exact integer.
- **Sorting could not be reached on a phone.** The headings were the only sort controls, and a list's cards hide the table head at 640px and below, so a sort could not be chosen, reversed or cleared there, a bookmarked one included. A phone gets a Sort list beside the filters, the same choices over the same state, as Data flow gives a phone its Connection list. `SortHeader` stays the control wherever the head shows.

## Review of #364 (Copilot), third pass: the sort list where any sorting heading is hidden, and a refresh that waits for a search (2026-11-14)

- **The Read and Write headings are hidden below 1600px** (`wide-col`), not only on a phone, and the Sort list showed on a phone alone: on most laptops those two sorts could not be chosen, and one that came with the address had no control showing it. The list shows wherever a sorting heading is hidden, which is below 1600px; its query is `.wide-col`'s, and the breakpoint test holds the two together.
- **The list lacked the descending Read and Write orders** the headings give, so such an address showed "—". It names every order of every sortable column.
- **A Catalog refresh could overlap a search past a cut listing.** The search's answer was dropped by the reload, or added a table to the newer listing that the reload had just found gone. A namespace is not read again while a search of it is out, and a search is not started while its namespace is being read.

## Loading: skeletons for content, and a control that says its choices are loading (2026-11-14)

- **From #350,** with the maintainer's direction of 2026-11-14: tables and a page's first load use skeletons; the wizard's and other controls a person picks from show that something is running in the control itself. Before, the only loading state was a line of muted "Loading…" in about twenty places, which reserved no space, so a page jumped from one line to a full table.
- **`components/Skeleton`** has two shapes. `SkeletonRows` is five rows of bars in a table's own columns, in every list table (pipelines, connections, runs, users, roles, API keys, audit log, both Alerts tables, cloud credentials, the Catalog's two tables, Data flow's table); on a phone they are five cards of bars. `SkeletonBlock` is a column of bars for what isn't a table: a detail, edit or new page before it loads (`PageState`, and the three new pages that wait for their catalog), the Catalog's tree levels and pane, an API key's permissions, the wizard's columns, and the lazy-loaded charts. Each holds its words ("Loading…", "Loading charts…") visually hidden, for assistive tech and for a page read without styles.
- **Still, not animated.** "No decorative motion" stands: no shimmer and no pulse. Three recommendations the maintainer accepted: static bars; a refetch keeps its rows; nothing shows for the first 150 ms.
- **The wait** (`--dur-wait`, 150 ms) is a CSS animation of no length with that delay, filled backwards: it holds the bar invisible, then ends. No timer and no second render, and under reduced motion (which stops every animation) the bar shows at once. Measured in Chromium with every request held open: opacity 0 as the skeleton mounts, 1 after.
- **A paged list asked again keeps its rows** (runs, audit log, sent alerts) and sets `aria-busy` on its table, which dims the rows after the same wait. It is worked out from what was asked, not from a request being out: the rows on screen answer one page and set of filters (`answered`), and the table is busy while that differs from what is asked now. A poll asks the same thing, so a list that follows a run in flight never dims every few seconds.
- **`Select` takes `loading`**, the text to show in place of a value ("Loading tables…"), with a spinner where its chevron is; it is disabled and `aria-busy` until the choices arrive. In the wizard: both connection lists until the catalog has answered, the table list (which was a line of text above an absent field, and is now the field), and a source's or destination's schemas, only while there is none to show, so a default already chosen stays readable and usable. The folder picker's "Loading folders…" gained the same spinner.
- **Found by looking, not by the tests:** the first build gave the loading Select the class `loading`, which the stylesheet already had for the full-page "Loading…" before sign-in is known (`min-height: 100vh`); the Select filled the screen. It is `busy`, as a busy icon button is. All 1,277 tests passed with the fault in.
- **Tests that changed:** the wizard tests' `choose` helper waits for a Select that can be opened, since the table field is now there, disabled, before its tables are; the route step's test of "Loading tables…" asserts it in the field.
- **Not done:** the full-page "Loading…" before the session is known (`App.tsx`: there is no layout to draw yet, signed in or not); a busy state on the buttons that start a request, and anything between a click and a new route's first render, both in #350's list to audit and outside this direction; the Overview's zeros before load (#277, fixed earlier). The Restart dialog's "Loading past runs…" stays a line under its radio.
- **Checked here:** lint, format, type check, 1,277 tests, build; screenshots in Chromium of the pipelines list (desktop and 390px), runs in the light theme, a pipeline's page, the wizard, the Catalog and a new connection, with every request but `/me` never answering. Not checked: a screen reader, forced colors (the bars carry a transparent border for it, not looked at), and print.

## Review of #379 (Copilot): skeleton cells under their headings, no dimmed rows, and a picker that knows both its lists (2026-11-14)

All five findings were real.

- **Skeleton cells ignored the column tiers.** A table hides its `wide-col` columns below 1600px and its `opt-col` ones up to 1023px, headings and cells alike; the skeleton's cells had no class, so at 1440px the pipelines table showed seven bars under five headings. (It is in the first screenshot, and I read it as the actions column.) `SkeletonRows` no longer takes a column count: it reads the table's own header before the first paint and makes one cell a heading, in that heading's tier. Measured in Chromium: 5 and 5 at 1100px and 1440px, 7 and 7 at 1700px.
- **The Catalog's tables skeleton had a column too many** while loading, when the header has no Pipeline column yet. The same change fixes it: the count is the header's.
- **On a phone the cards showed at once.** The wait held back the bars but not the row, which below 640px is a card with its own fill and outline. The row waits too.
- **Dimmed rows failed contrast.** At 0.55 opacity the light theme's text was 4.01:1 and its muted text 2.29:1, on rows that stay readable and clickable. The rows now keep full contrast: the table still sets `aria-busy`, and the pager says "Updating…" with a spinner after the wait.
- **The wizard's connection pickers took their loading state from the connector catalog alone.** With the catalog answered and the connections still out, the picker opened onto nothing; with the catalog failed, it said "Loading connections…" for good. Loading is now either list not yet answered or failed, and the picker stays closed without the catalog, as before.
- **Tried and dropped:** the pager's note as a `role="status"` region. Pages that already have one (the audit log's download, a pipeline's page) find theirs by role in tests and would announce two; the table's `aria-busy` is what assistive tech gets.

## Review of #379 (Copilot), second pass: a column a phone card leaves out says so on its heading (2026-11-14)

- **The runs skeleton showed two fields too many on a phone.** Duration and Skip are `card-hide` on their cells, so a run's card leaves them out, but their headings carried only `opt-col`; the skeleton, which takes its cells from the headings, drew a bar for each that went when the runs arrived. Both headings carry `card-hide` now. The head is not shown on a phone, so the class changes nothing else. No other table has a `card-hide` column: the audit log's Details cell is left out only when it is empty.

## A pipeline's page: settings in three groups, and its own skeleton (2026-11-14)

- **A long column name ran over the tile beside it.** The summary card was one grid of tiles at least 112px wide, and a tag does not wrap: with a key of `organization_identifier`, `order_line_reference_number` and `warehouse_location_code`, the key's tags covered the Cursor and Columns tiles, and a long cursor did the same. Reported by the maintainer; reproduced in a screenshot.
- **The card had outgrown its grid.** It began with a few settings and now has up to twelve, in no order a reader could use. The maintainer chose, from three drawn layouts (the key on a row of its own, the key under the route, the card regrouped), the third.
- **Three groups, side by side, stacking where there is no room:** Behavior (read, write, delete, type changes, rows per run), Columns (primary key, cursor, copied) and Schedule (runs, next run, time limit, retries). Each is a `section` named by its `h2.label`, holding a `dl.kv` of label and value. Two labels changed to fit their group's heading: "Columns" is "Copied" and "Schedule" is "Runs". The description stays a list of its own, and the notes under the card are as they were.
- **A value takes what is left of its column.** A key or cursor column is a `.tag.fit` in `FullText`: several wrap one under another, and one longer than the column is cut with an ellipsis and shown whole on hover. Measured in Chromium with the key above, at 1440px and 390px: no value reaches past its group, and the page has no sideways scroll.
- **The page loads in its own shape** (`components/PipelineDetailSkeleton`), chosen over the six generic bars every detail page shows, which here read as half finished: the header's buttons (as many as the viewer's permissions will give), the card's route, three groups and totals, and the run history's table. Its headings ("Pipelines", "Run history") are the loaded page's own, in the same place. A failed load still shows `PageState` with the error. The other detail and edit pages keep the generic block.
- **Not done:** the guide's screenshot of this page (`docs/site/screenshots/pipeline-detail.png`) shows the old card; `npm run screenshots` needs a running stack. The skeleton shows no charts, since most pipelines' first paint has none yet.
- **Checked here:** lint, format, type check, 1,281 tests, build; screenshots of the loaded page at 1440px and 390px, the skeleton, and the loading select.

## Review of #381 (Copilot): a long column name wraps, it is never cut (2026-11-14)

- **Both findings were real, and one cause.** A key or cursor column longer than its group was cut with an ellipsis and shown whole on hover (`FullText`). A keyboard has no hover, nor has a touch screen, and a printed page kept the cut: for someone who may not open the edit form, the end of the name was nowhere.
- **Now the name breaks onto further lines inside its tag** (`.tag.fit`: `overflow-wrap: anywhere`, its height its content's), so all of it shows everywhere, with nothing to reveal. `FullText` is gone from the page. It stays right for a table cell, where a row can't grow and the whole value is a click away in the row's details; here there was room to grow and no other place to read the name.
- **Checked here:** at 390px, `order_line_reference_number` shows on two lines inside its tag, and the page still has no sideways scroll; at 1440px each name is on one line.

## Toasts stack (2026-11-15)

- **Asked for by the maintainer:** several toasts at once were a column up the corner of the window, over the page's own controls. They should stack, the newest on top of the ones before it, staggered so it shows there is more than one, with a button to open them.
- **The newest toast is whole and in front.** Up to two before it lie behind it at its size, each showing an 8px edge above the one in front and a little narrower, with their text hidden; any older are in the stack and out of sight. However many there are, they cover one toast's worth of the page.
- **A toast behind is `inert`:** its text was announced when it arrived (`role="status"` or `alert`), and its Dismiss button is not one to reach by Tab while it can't be seen.
- **The button over the stack** says how many there are ("Show all 3 notifications", a chevron up) and opens them into the column they were before, newest on top; open, it says "Stack notifications" (a chevron down) and closes them. It has `aria-expanded`. One toast alone has no button.
- **An opened stack that is down to one toast starts the next stack closed.** The first version kept it open: the test written for it failed, and it was fixed before anything was pushed.
- **An error toast stays until dismissed,** as before, so it can be behind a newer one; it comes to the front when that one goes, or is reached by opening the stack.
- **Checked here:** lint, type check, 1,286 tests, build; screenshots in Chromium of three toasts stacked and opened, from the component's markup placed in the built app. Not checked: a screen reader, a phone, and a real run of several toasts arriving one after another.

## Review of #388 (Copilot): a toast behind is still announced, and an opened stack scrolls (2026-11-15)

- **A toast raised behind another was never announced.** Two toasts raised in one go (a save that also warns: `PipelineActions`, `ConnectionEdit`) put the first behind the second from its first render, and a toast behind was `inert` with its text `visibility: hidden`: gone from assistive tech before it had been read, and then removed by its timer. A toast behind now keeps its role and its text, hidden to the eye by `opacity`; only its Dismiss button is `inert`. This is the announcement toasts had before stacking, no better and no worse.
- **Tried first, and dropped:** announcing from two always-present live regions, with the roles taken off the toasts. It is the more reliable design (a region that arrives with its text is not always read), but each message is then on the page twice, and 23 tests that find a toast by its role or its text failed. Left for its own change if a screen reader shows toasts going unread (#246).
- **An opened stack could run off the top of the window,** past its own button, where no scrolling reached it. The column is now never taller than the window and scrolls under its button. Toasts are newest first in the page as on screen, so the column opens at the newest and Tab reaches it first. Tried in Chromium with twelve toasts in a 520px window: the button at the top, the column scrolling, the newest in view.

## Review of #388 (Copilot), second pass: a focused Dismiss button stays in reach, and a long toast scrolls (2026-11-15)

- **A newer toast took the focus out of the toasts.** With the keyboard on a toast's Dismiss button, an action finishing put a new toast in front; the focused button went behind it, `inert` and unseen, and the focus was dropped. The toaster now knows which toast's Dismiss button has the focus, and while that toast is not the newest the stack shows open; it stacks again when the focus leaves. A click on the newest toast's own button changes nothing, so nothing moves under the pointer.
- **A message longer than the window ran past it while stacked** (a save that names every pipeline it restarted): only the opened column scrolled. The front toast now scrolls inside itself at the window's height; the edges behind it are laid out from its box, so they stay unclipped.

## Review of #388 (Copilot), third pass: the stack stays open while the focus is on any of its buttons (2026-11-15)

- **The fix above had a fault of its own.** The stack opened over a focused Dismiss button and closed as soon as that button lost the focus, whatever took it. Pressing "Stack notifications" moves the focus to that button first: the stack closed and the button moved before the press landed, and the press, finding the stack closed, opened it again.
- **Now** a stack that opened over a focused button stays open while the focus is anywhere in the toasts, and closes when the focus leaves them altogether or the button is pressed. A regression test moves the focus to the button before pressing it.
- **Not tried in a browser:** the tests fire the focus and blur events by hand, and the order a real press delivers them in is the browser's.

## Audit follow-ups: a pipeline's runs say they are being read again, API keys say what moved, and types match the API (2026-11-16)

- **Found in** the codebase audit, by reading.
- **A pipeline's run history** was the one paged list that kept its rows on another page or filter without saying so: no `aria-busy` on the table, no "Updating…" in its pager. It now works it out as the Runs page does (`answered !== asking`); a poll asks the same thing and marks nothing.
- **The API key form** ticked and unticked boxes by themselves with nothing said, which the role form stopped doing on 2026-11-13. Both now render `components/PermissionGrid`, which owns the ticking rule and the `role="status"` line, so there is one grid.
- **Types:** `User` claimed list rows carry `permissions` and that `/me` might omit `tenant_name` and `version`; `StreamSchema`'s `primary_key`, `sampled` and `cdc` and the stream lists' `pipelines` were optional though the API always sends them. `UserRow` is `UserOut` and `User` is `MeOut`; the rest are required, and their `??` fallbacks are gone. Test fixtures carry the fields as the server sends them (`schemaOf` in the edit form's tests).
- **Removed:** the Layout test "shows none when the API gave none". `/me` always carries the version.
- **Tested** under jsdom. Not heard through a screen reader.

## The pipelines list fits at 1024 with a run in flight (2026-11-18)

- **Found** while the end-to-end specs for #283 were written: with a pipeline whose last run was still active (a retry waiting an hour), the rail spec measured the pipelines table 3 to 5px past its frame at 1024. Its Last run cell held the status, the run's five stages (about 84px with its gap) and the time on one line. No spec had an active run when the table was measured, so CI never saw it.
- **Now** the status and the time are one unit (`.run-at`) that never breaks, and the stages come after it and drop under it when the column has no room (`.run-when` wraps). A finished run has no stages, so its cell is one line at any width. The first attempt let the whole cell wrap: the table then gave the column its narrowest width and every row wrapped, "Succeeded / 7m ago" included, at 48px. Measured in Chromium at 1024: rows stay 40px, a run in flight shows its stages under its status and time, and the table fits.
- **The rail spec** now makes a pipeline whose retry waits queued before it measures the three lists, and cancels it after; it fails without the change (3px).

## The wizard is a form (2026-11-18)

- **Left from #335's "seen and left":** the rule that a form's primary action is a submit button in a real `<form>` held everywhere but the wizard, a `div` whose Next and Create pipeline were plain buttons. Enter in any of its fields did nothing.
- **Now** the wizard is `<form noValidate>`; Next and Create pipeline are its submit buttons, still disabled while `blocker` holds, and the submit handler checks the same blocker, so Enter moves on or creates exactly when the button would, and never a second create while one is out. Every other button in its steps already said `type="button"`, and it opens no dialog whose form could submit it from a portal.
- **Fields that own Enter:** the folder picker already prevented it. The new namespace's name now does too, and creates the namespace on Enter as its button does; inside a form, Enter there would otherwise have submitted the step. Both leave an input method's keys alone (`lib/keys.ts:isComposing`), Copilot's finding on #420: with a Japanese or Chinese input method Enter confirms a candidate, so half a name was created, and in the folder picker the arrows and Enter, which move among candidates, opened its list or took the path half-typed (the picker's own from before). Most browsers mark such a key `isComposing`; Safari ends the composition before the Enter's keydown, which then carries `isComposing: false` and the key code 229, so both are checked.
- **Checked:** two unit tests, each failing without the change (a submit on the route step goes nowhere until Next could; Enter in the new name creates it, and only with a name); the wizard's 252 tests; `e2e/pipeline.spec.ts`, `columns.spec.ts` and `phone.spec.ts` against a local stack; the card's box in Chromium identical as a `div` and as a `form` (960 × 251, same margin and padding).

## Edit pages load in their form's shape (2026-11-18)

- **Left from #335's "seen and left":** only a pipeline's page loaded in its own shape; the connection, role, cloud credential and pipeline edit pages showed `PageState`'s generic block, six bars at form width under the section's heading, so the page changed shape when the form arrived.
- **Now** `components/FormSkeleton` draws the form's own card: its classes (`card form form-page` for the connection and cloud credential, `card form roles-editor` for a role, `card form wizard full` for a pipeline's edit), so it has the loaded card's width and grid; a label bar and a field-height bar per field (7, 6, 2 and 8: the first three as the loaded forms have them, the pipeline's form far longer than a screen); a role's fields in `role-fields` over six permission-group boxes; and the actions. `PageState` takes it as `loading`; an error still shows in its place, as before.
- **Measured in Chromium at 1440** with every API answer held but `/me`: each skeleton's card starts where the loaded form does (80px down) and has its width (1144px for the column forms, 960px for the other two). Its height is the screen's worth, not the loaded form's (306px against 1265px for a connection): the forms run past the screen, and what matters is that the card and its columns don't change when the data comes.
- **Tested:** the four pages' loading state, each in its form's classes with its words; the connection's seven fields and the role's two fields and six groups counted.

## UI consistency audit: 17 picks (2026-11-20)

- **Found by** capturing every page, wizard step and dialog of a running 0.31.1 stack in both themes and comparing them with each other and with `web/CLAUDE.md`. Each finding was shown to the owner as the current screen beside one or two options rendered in the running app; the owner picked all 17.
- **Dead ends removed:**
  - Delete on a connection in use opened a confirmation whose Delete was disabled. The row's button now carries the reason (`DeleteButton`'s `reason`) and opens nothing. A connection whose pipelines weren't looked up (no `pipelines:view`) still gets the dialog, and the server's refusal.
  - A disabled submit explained itself under the buttons (wizard, role, cloud credential, pipeline edit), beside them (API key) or not at all (connection form, every dialog). Now always on a line under the buttons; `ConfirmDialog` takes `why`. The password dialogs give only what the note under their fields doesn't: the first version said "The passwords don't match." twice, which three unit tests caught.
  - A run that never started showed its queue time under Started in grey behind the one word "queued". It now shows the time and "queued, never started", or "queued, not started yet" while the run is still active.
- **The wizard:** its four steps are named above the heading (it said only "step 2/4"); the submit is first on every step (it moved from first to second after step 1); the last step asks the name first (it sat between the retry settings and the review).
- **A pipeline's page** names Edit and Run now; six identical icon buttons headed it. The icon-button rule was written for rows.
- **One way where there were two or three:** filters say All (Pipelines and Alerts said Any); a required field is marked with an asterisk (the wizard used a chip; the API key form, the wizard's name and every dialog used nothing); schedule types are in words (the wizard and the edit form showed `SLA_DRIVEN`, the lists "SLA 1h" and "Manual"); a tag holding a word is in the interface font (`.tag.word`); Refresh, Restart and Rotate each have a glyph (they shared one, on API keys a few pixels apart); the connector picker shows the display name alone (it showed the stored key under it, against this file's own rule); Overview has a subtitle; Alerts heads its first list; the Users filter is labeled Email; a single page of results shows no paging buttons.
- **"Freshness SLA", not the "Freshness target" the option was rendered with:** the app already says SLA in the pipelines list and on the Alerts page, and a second word for it would be a new inconsistency.
- **Checked:** `npm run lint`, `format:check`, `npm test` (1,360) and `npm run build`; `npm run e2e` against the compose stack (36). The rail spec failed once in the first full run (its link's tooltip never showed) and passed alone and in the second full run; its cause was not found. Each change was looked at in Chromium at 1440 in the dark theme, and the wizard's steps at 390.
- **Not done:** the guide's screenshots show the old screens. Retaking them needs a fresh stack (`docker compose down -v`), which was the owner's to wipe.
- **Seen and left:** the pipeline edit form is one 2,600px column with Save only at its foot; each duration is three controls, three times on a screen; the audit log's Details shows raw field names and its date filters follow the browser's format; an empty Pipelines list with no connections offers nothing to press; the connection form's "Sign in with" and "Who can use it" are plain radios where the same shape is an option card elsewhere; the required mark is the same inline span in eleven places.

## UI consistency audit, second batch: 10 picks (2026-11-20)

- **From** the first batch's "seen and left" list, rendered the same way and picked by the owner, all ten.
- **A role change confirms.** The select in a user's row called `setUserRole` on choice; one stray click changed someone's access. It now opens a dialog that says who, to what, and how many permissions they gain and lose (counted from the two roles; nothing is said when either isn't listed). A refusal stays in the dialog.
- **The pipeline edit form** was one 2,600px column with Save under the last field. It has three headed parts, the groups a pipeline's page uses, and its actions are pinned to the window's foot.
  - **Why it needed more than CSS on the form:** `main.content` had `overflow: auto` though only the window ever scrolled. That makes it the container `position: sticky` sticks to, so nothing pinned. It is now `overflow-x: clip`. All 36 end-to-end specs pass with it, the phone and rail specs that measure widths included.
- **An empty Pipelines list** offered New pipeline, whose wizard can't pass its first field without connections. It now asks (one request, only when the list is empty and only of someone with `connections:view`) and says what is needed.
- **Durations** showed chips, a Custom box and a Unit switch at once, three times a screen. The box and unit now show only for Custom.
- **Hidden behavior options** were explained as "REPLACE (REPLACE requires read strategy FULL_LOAD)". The reasons keep naming the option, since other places show them alone; `withheldText` rewords them beside the name.
- **Choices with a description** were bare radios on the connection and cloud credential forms. They are option cards. The cloud credential's access cards are stacked, not side by side: its role boxes belong under "Admins and the roles ticked", the first choice, which a test already held.
- **Record totals** read 0 four times over "0 successful runs" before a first success. Dashes, and the reason once.
- **Audit details** showed the API's keys. Known keys are worded (`with a password`, `pipeline 814b985e`, `Changed schedule, retries`); an unknown key still shows, with its underscores as spaces. A pipeline's name in place of its id needs the server to record it: not done.
- **The password rule** sat under the confirmation; it is under the password, and the mismatch under the confirmation.
- **Titles** on new, edit and detail pages sat 2px lower than on list pages; all now use `.titles`.
- **Checked:** lint, format, `npm test` (1,368), `npm run build`, `npm run e2e` (36: 35 in the full run and `catalog.spec.ts` alone). That spec failed in the full run because its `getByRole('link', { name: 'Catalog' })` also matched Overview's links to a pipeline named "Product catalog" in the stack's demo data; it passes once other runs fill Overview. The spec's locator wants `exact: true`; left for the owner. Each change was looked at in Chromium at 1440, and the pinned bar at 390.
- **Seen and left:** the restart dialog's "Start from" is still radios with descriptions (a dialog, 460px wide); the pipeline edit page's loading skeleton doesn't draw the three headings; the audit log's native date inputs.

## Review of #444 (Copilot): Refresh asks for the connections again, and the wizard's two required fields say so to assistive tech (2026-11-20)

- **Refresh on an empty Pipelines list** read only the pipelines. The connections were asked for once, by an effect whose inputs (the list being empty, the permission) never changed afterwards, so connections added in another tab left New pipeline blocked until a reload. Refresh now asks for both.
- **The cursor and the key lost their required state for a screen reader.** The asterisk that replaced the "Required" chip is `aria-hidden`, and neither field had a control that took `required`, which the rule written in the same change asks for: the cursor is a `Select` (a button, which has no `required`), the key a table of boxes.
  - `Select` takes `required` and sets `aria-required` on its combobox.
  - The key's label says " (required)" in visually hidden text. Not `required` on the boxes: that would say every column must be ticked.
- **Checked** by unit tests only; not heard in a screen reader.
- **Second pass:** the audit log's words for a restart a connection edit caused matched `because: 'connection'`, the pipeline's `restart_from.because`. The audit event records `connection.update` (`routes/connections.py`), so the phrase never showed. It matches the audit's value now, and the test uses it.

## The Catalog shows only the tables pipelines write (2026-11-20)

#449. The Catalog listed everything in a destination's schemas and told Ferryman's tables apart by the two columns it adds (`_extracted_at`, `_deleted_at`). #450 adds `_deleted_at` only where a pipeline soft-deletes, and #451 makes the lineage columns opt-in, so that test stops working; and the user wanted the Catalog kept to the tables configured in Ferryman.

- **What it lists** is the control plane's: a connection's tree is `GET /connections/{id}/targets`, which the wizard already used (each pipeline's effective target, grouped by namespace in `targetsByNamespace`). No destination is listed any more, so `list_tables`, the prefix search, the cut listing and the 50,000-file limit for a container went, and so did "No pipeline", "Ferryman table" and the **Only tables Ferryman writes or wrote** switch.
- **What a table holds** is still read from the destination, only when it is opened: `GET /connections/{id}/table` describes only a table a pipeline on that connection writes, and answers `exists: false` before its first run, which the pane says as **Not made yet**, with no figures.
- **Permission:** the Catalog asks for `connections:use` and `pipelines:view` both (the user's choice): what it shows is pipelines, and describing a table uses the connection. A role with only `connections:use` loses the page. `RequirePermission` and the menu's `needs` took a list as "any of" (Organization), so `{ all: [...] }` was added (`auth/permissions.ts:PermissionNeed`, `meetsNeed`): a list there would have shown the page to someone with only `pipelines:view`, whose every request it makes is refused.
- **Refresh** at a table reads its rows, size and columns again (asked for by the user), and keeps them on screen meanwhile, the columns `aria-busy`, rather than blanking the pane; at a connection or schema it reads the targets again. A refresh while one is in flight isn't sent (`asking`).
- **A restricted connection** still names the tables its pipelines write, as plain text, never a link that would describe them.
- **Checked** by unit tests and the engine's API and connector tests; `e2e/catalog.spec.ts` was not run here, and the guide's screenshot (`catalog.png`) still shows the switch: retake it with `npm run screenshots` on a fresh stack.

## The wizard makes pipelines for several tables at once (2026-11-21)

#426, from the adoption review: loading a warehouse means whole schemas, and the wizard made one pipeline a pass. The design is `docs/superpowers/specs/2026-11-21-many-tables-wizard-design.md`.

- **Decided by the maintainer:**
  - It lives in the wizard, as a second path chosen above it (`?tables=many`), not in the Catalog, which lists only the destination tables pipelines write (#449).
  - One pass is one source and schema and one destination and schema, with one behavior and schedule for every table ticked. No per-table strategy: a grid of four choices a table was judged too much for a schema of 200, and a mixed schema takes two passes.
  - Tables are ticked by hand, with a name filter and "Select all shown". Nothing is picked for the user.
  - A table that can't take the shared setup is left out with its reason. Never a fallback strategy, which gives a pipeline nobody chose.
  - One `POST /pipelines` per table, from the browser, with a result per table. No bulk route: create connects to nothing and is cheap, a bulk route would be a second way to make a pipeline, all-or-none would hold the connection and database locks across every insert, and #425 (pipelines in files) needs per-pipeline create with per-item results anyway.
  - Names are the wizard's existing default. No staggering of first runs: the review says how many will queue.
- **A sibling flow, not a mode in `Wizard.tsx`**, which is built around one table throughout (its columns, key, cursor, draft, pre-flight and `blocker`). What both need is shared instead: where a pipeline writes by default and what a request carries (`wizard/route.ts`), and which options are offered (`wizard/behavior.ts`). `PipelineEditForm.tsx` keeps its own copy of the option corrections, as before this change.
- **The builder's calls,** not the maintainer's:
  - 200 tables a pass, since each costs two connections to the source (its columns, then pre-flight); four requests at a time; creates one after another.
  - The cursor is offered as the ticked tables' column names with how many have each, not a typed name.
  - A source with read settings of its own (Cosmos DB's `json_columns`) is not offered, like a folder source.
  - A default pipeline name already taken leaves the table out before create, when the user may list pipelines; without `pipelines:view` it is the API's 409 on that row.
  - Target tables and pipeline names are given out in the source's listing order, so of two tables the destination folds to one name the later moves to `<schema>_<table>` or is left out.
  - A pre-flight that couldn't run counts as ready, as in the wizard of one.
  - The choice between the wizards is rendered by the page, above the card. Inside a wizard it was replaced with the wizard on a change, and lost the focus.
  - The many-tables wizard has its own source, schema and destination selects: `RouteStep` takes one stream.
- **Verified:** unit tests for the shared functions, the picker, the per-table logic and the wizard (every left-out reason, a create failing mid-pass, two fast presses, a setup changed after its checks were asked); `e2e/pipelines-many.spec.ts` against the compose stack; `Wizard.test.tsx` passes unedited.
- **A review of the whole branch** (a fresh reviewer, before the pull request) found the refactor of `Wizard.tsx` faithful and six faults, fixed there, each with a test that failed first: a long left-out reason was cut with no way to read it; pre-flights were bounded per batch, not in all, and a setup left behind was still checked; a pass of creates went on after the wizard was left, a sign-in after an expired session included; the data-loss acceptance carried over to a changed setup that named the same columns; the earlier steps could be reached once a pass had started, and changed what Retry failed sent; and a restored table the source no longer listed, or that had gained a pipeline, stayed ticked with no box to untick. Six lesser findings were fixed afterwards at the maintainer's word, the same way: the body pre-flight and create send is now built by one pair of functions for both wizards (`route.ts:pipelineSpec`, `createBody`); the route's three selects are marked required (the wizard of one's `RouteStep` still isn't, which is older drift and its own change); Try again names its table and is not offered once a pass has started; each visit to the review asks pre-flight afresh, as the wizard of one does, so a refusal for something since put right is lifted; a table pre-flight refuses holds no target or pipeline name a later table could take; and a default pipeline name past the API's 255 characters leaves its table out before create.
- **Copilot's review of #469** found four faults, fixed there, each with a test that failed first: a pre-flight answer from an earlier visit to the review could land under the same request and make a row Ready before that visit's own answer; with both ends in one database's schema, a table's fallback name could be another ticked table, which `REPLACE` would then empty before its own pipeline read it; the tables' columns were read four at a time per batch, not in all, and reads for a source left behind were still sent; and the pipelines writing the destination were asked for of someone without `pipelines:view`, which the route refuses. Reads and checks now each go through one queue (`lib/pool.ts:workQueue`). The wizard of one asks for the destination's targets without that permission too, which is older and its own change.
- **Copilot's second review** found three more, fixed the same way: a draft reloaded at the review could be created from before the source had listed its tables again, so a table that had gained a pipeline since was still offered; the fresh pre-flight of each visit was asked only when the review was reached by Next, not by the browser's Back and Forward; and Add a connection came back to the wizard of one, not this one.
- **Copilot's third review** had no open finding and named two in code it had passed before, fixed the same way: a default target was judged with the space a table's name ends in and sent without it, so it could pass as free and land on a table something else holds (`route.ts:defaultTargetTable` now judges the name as sent, for both wizards); and a create whose answer was lost was marked Failed though the pipeline existed, and Retry failed was then refused for its name with no link. Retry failed now looks first for the very pipeline it sent, every stored setting compared with the create's own body (`many.ts:sameAsSent`; the fourth review asked for all of them, where the first answer compared the name, route, strategies and key; the fifth found that the API stores the lineage columns sorted, and reading its create for the rest found it also stores a destination's default options that were not sent, so those two are compared as the API stores them), for someone who may list pipelines and only for a create the API did not refuse (anything but a 4xx: an answer lost, a server error); a create the API refused is simply sent again, and without `pipelines:view` the row keeps the API's refusal. A table left with a name that is still another ticked table, its fallback taken too, is left out saying so.
- **Copilot's sixth and seventh reviews** raised nothing new and left two things to a person, both then changed at the maintainer's word: a table's columns read before the source was changed were accepted when it was changed back to the same source (the same columns today, but an answer for a route already left); and a pass in which every create was refused left no way back to the setup, with the draft already cleared, though pre-flight is never told the schedule and so can't refuse it first. A read now belongs to the route it was asked on, the draft is kept until a pass has made a pipeline, and a pass that made none offers Back. The eighth review found that Back too generous: no row marked Created is not nothing made, when every answer may have been lost. Back is now offered only once the API has refused every row, and a row whose answer was lost stays unsettled through a retry refused as a conflict. The ninth left one more to a person: with both ends in one schema, a table's `<schema>_<table>` fallback could be a table of the source nobody had ticked, which `REPLACE` would empty. Every table the source lists is now reserved, not only the ticked ones. The wizard of one still offers that fallback over an existing table, in a field the user sees and can change; that is older and its own change. The tenth named, in its summary only, names judged otherwise than they are sent: a pipeline's name was measured in UTF-16 units and with the spaces around it, though the API trims it and counts characters (`schemas.Name`), so a name with characters outside the basic plane was left out at half its allowance, and a padded one passed the check for a name already taken; and `targetTableProblem` measured and looked up a typed table with its spaces, so `orders ` passed as free of the pipeline writing `orders`, and of the table read, then was sent as `orders`. Both are now judged as sent. The eleventh left two more to a person. A pass cleared the draft when it ended, wherever the user was by then: left mid-pass and the wizard opened again, the last create's answer cleared the draft begun since. The draft is now let go with the first pipeline made, and only while the wizard is on the page. And under `INCREMENTAL`, tables whose columns couldn't be read offered no cursor, with the only Try again on the review, which can't be reached without a cursor: when every read failed there was no way on but to leave Route and come back. The Behavior step now says how many could not be read, and why, under the cursor, with Try again for all of them. The twelfth left one: a destination chosen while a namespace was being created dropped that create's answer, and with it the only thing that ended "Creating…", so the new destination's create buttons stayed disabled. Choosing a destination now ends it. The wizard of one had the same fault, older, and is fixed with it.
- **Not verified:** a real phone, a screen reader, and a schema of hundreds of tables against a real source: the 200 limit and the pool of four are not measured.
- **The guide's screenshots** were retaken on a fresh stack (2026-11-21), the four of the wizard now with the choice above the card. The several-tables path has no screenshot of its own.
- **Still open:** Choosing CDC for many tables of one Postgres source can run it out of replication slots with no warning (#464). A burst of first runs is claimed ahead of everything queued after it, and nothing limits runs per source (#465).

## A connection's form has a limit on runs at once, and its skeleton an eighth field (2026-11-22)

- **The field** (#465): "Runs at once" under a Load section, a number field as the retries field is, empty for no limit. Text the browser can't read as a number reaches the page as an empty value, which would have saved as no limit while the field still showed what was typed: `validity.badInput` refuses it.
- **The skeleton follows the form** (Copilot's third review of #472, in its summary alone): the edit page's `FormSkeleton` drew seven fields, "as the loaded forms have them" (the 2026-11-18 section), and the form now has eight. It draws eight. The skeleton's card is a screen's height either way, so one more bar moves nothing when the form arrives; the count is kept true so the next field added is one more, not a guess.
- **Not verified:** the field, the list's limit tag and a queued run's waiting line were tested and built, not looked at in a browser.
- **Looked at in a browser the next day's work** (2026-11-22, on the compose stack at 0.34.0): the form's field, its refusal and the waiting line read as meant. The list did not: a connection both restricted and limited showed its two tags and no name, since the tags are in the name's cell and the name was the only part allowed to shrink. The cell now wraps (`name-cell tagged`): the name keeps 20 characters' room and the tags go under it; the limit's tag is "At most N at once", and the list says once under the table what it means, as it does for Restricted. An end-to-end test measures the name's width beside both tags.

## A connection's check dialog, and its state on the list (2026-11-22)

- **The check dialog** (`components/ConnectionCheckDialog`, #288): Create and Save build what they would send, then open it. It runs the check and lists each thing asked, as each role, with how it came out, and under a failure why and the statement that grants it. Nothing is offered to save while a check has failed.
- **A check that passed whole saves at once** (the designer's call, confirmed by the maintainer 2026-11-23: "Save the connection if the checks all pass"): with nothing failed and nothing left unchecked there is nothing for the person to decide, and a second press would be ceremony. What could not be checked, or an edit that restarts pipelines, waits for the button.
- **One dialog for an edit.** The "Restart pipelines" confirmation is now the check dialog with the warning under its checks, the same title and "Save and restart"; the dry run still comes first, so the form's own refusals are seen before anything connects.
- **Only the check asked for last is acted on:** under StrictMode the opening effect runs twice, and both answers saved.
- **Test on the list** opens the same dialog, read-only, in place of a toast and a spinner on the button.
- **A connection's state** (#484): a Paused or Disabled pill beside the name, and Pause or Resume, Disable or Enable, for whoever may edit it and may use it, each confirmed with what it stops or starts and how many pipelines use it. A disabled connection offers Enable alone.
- **A held pipeline** shows its connection's state as a pill with "by" and the connection's name, where its own status would be if it had one to show; Run now says why it can't. Its own schedule is still its own to pause.
- **A held queued run** shows Paused or Disabled where it showed Queued (`runs.shownStatus`); what is stored stays QUEUED.
- **The wizards' pickers** take the choice from one rule (`route.connectionChoice`): no access, then disabled (not choosable), then paused (choosable, saying its pipelines wait).
- **Looked at** in Chromium on the compose stack: the check dialog with a failed check at 1280px and 390px, the Connections list with a paused, limited connection and its actions, and the Pipelines list with a held pipeline. A first screenshot of the dialog was taken mid-way through its opening fade and read as translucent; settled, it is as designed. Also through the end-to-end suite (43 tests, the new flows among them). Not looked at: the resume and Test dialogs' own layouts, and a held run in the runs table (covered by tests only).
- **From the branch's review** (2026-11-22): the connection's edit page showed nothing of its state and had no way to resume it, though the design named the page: the pill is under its title and the actions beside it, from one component the list uses too (`components/ConnectionStateActions`). The save at once on a whole pass, left to the maintainer then, was confirmed 2026-11-23.
- **From Copilot's first review of #485** (2026-11-22): the data flow said Disabled for a pipeline paused itself on a disabled connection, where the Pipelines page said Paused. `dataFlow.standing` asks the connection only when the pipeline is itself active, as that page does.
- **From Copilot's third review of #485** (2026-11-22): the check dialog's row class, `.check`, is also the class of the column table's Key and Copy cells, and its unscoped `display: flex` took those cells out of the table's layout in the wizard and the pipeline's edit form. The rules are `.check-list > .check`, and a test over the stylesheet refuses a bare `.check` selector. Missed because the dialogs were looked at in a browser and the column table was not.
- **A saved check stays until it is closed** (2026-11-23, asked for by the maintainer on trying 0.35.0): the dialog closed the moment the save returned, so the checks that passed were on screen for the length of a request and never read. It now becomes "Connection saved", one Close over the same checks, and closing it is what goes back to the list. The same after a save made from its button (something not checked, a restart): one behavior, not two. The edit page's toasts (restarted pipelines, warnings) follow the close.
- **A failure inside a list card is inset** (2026-11-23, seen on 0.35.0 in the Catalog): the pane puts a table's load error straight in the card, and `.error` has no inset of its own, so it sat against the card's edge. `.list-card > .error` takes the help line's padding; a stylesheet test holds the two together. Looked at in Chromium at 1280px.
- **From Copilot's review of #487** (2026-11-23): the saved state removed the button that had the focus, and `ConfirmDialog` sets its focus and Tab trap up only when it mounts, so the focus fell to the page and Tab reached the form behind. The saved dialog is a dialog of its own (`key="saved"`), which mounts and takes the focus; tested from a focused button.
- **From Copilot's second review of #490** (2026-11-23): Test on the list, which saves nothing, told its reader to read the warning "before you save"; read-only, the line is "Nothing failed. There is a warning." And the guide's sentence on Test said any missing right fails it.

## Settings forms are rows of two, sized for what they hold (2026-11-23)

- **Reported by the maintainer** after using the forms: some boxes were crunched and others laid straight across the screen, with no room to see what was typed. This replaces the layout of "Settings forms fill the page" (2026-10-26), which the maintainer had also asked for.
- **Measured** at a 1440px window, the form 1,144px wide in three columns of 349px, a pair sharing one column: Host 227px (about 25 characters, where an Azure or RDS host name is 40 to 60), Port and Schema 110px each, Snowflake's Role 110px, a SAS token, an account key and a private key 349px. On PostgreSQL the third column was empty beside the two squeezed pairs; on Blob Storage and Cosmos DB an account, a container and a secret sat in one row.
- **The cause** was one rule for every field: equal columns filled left to right, and in a pair the second field 110px whatever it held.
- **Now** the two forms (`.form-page`) are rows of two at `--w-form-wide` (960px). A plain field takes half a row and the next sits beside it; a pair, a section heading, a choice and the actions take a whole row. A pair splits evenly, unless its second field is marked short (a port), which takes 112px and leaves the host the rest. A field marked full takes the row. One column on a phone, where an even pair stacks and a host and port stay together.
- **Chosen from renders** of the PostgreSQL form in the running app, beside one that kept the full width with sized fields and SSL mode's radios in one line. The maintainer chose the rows: the full-width one still put four unrelated fields in a row, which stretched further on a wider screen. The other four connectors were then rendered the same way and accepted.
- **Measured after**, at the same window: Host 774px and Port 112px; Database, Schema, Warehouse, Role, User and Password 443px each; the private key 910px.
- **The connector says it**, as it says its pairs: `x-width: short` on a port, `x-width: full` on a secret pasted whole (a SAS token, Cosmos DB's key, Snowflake's private key). `tests/connectors/test_validation.py` holds which fields have which.
- **SSL mode is a select.** Its seven choices (Default and libpq's six) wrapped into three ragged rows of radios. A connector's setting with more than five choices (`ConnectionForm`'s `RADIO_MAX`) is now a `Select`, named by the field's label and described by its help; up to five stay radios, and two or three a `Segmented`. The maintainer's choice, against the rule that more than three choices are a row of radios, which stays for everything shorter.
- **Snowflake's private key is a text box of six lines** (`x-multiline`), asked for by the maintainer: a PEM key is some 28 lines and the one-line password box showed none of it. It is not masked, since no multi-line box can be; like every secret it is never returned, and an edit shows the "unchanged" placeholder. The connector already read a key with or without its line breaks, so nothing changes in how one is stored or parsed.
- **Help that only repeated its title is gone**: "Name of the database to connect to" under Database, "Username for authentication" under User, "ODBC driver name" under ODBC driver. A port's is "Defaults to 5432.", which no longer wraps under its box. A test refuses those phrases in any connector.
- **The cloud credential form** takes the same grid, as the two were kept alike before: its directory and application ids are 443px each, enough for their 36 characters.
- **The guide's screenshots** were all retaken (`npm run screenshots`), asked for by Copilot's review: three showed the old forms, and the rest had been out of date since the sidebar, the filters and the waves changed. Taken against a second compose project on other ports and another subnet, so the stack in use was not wiped.
- **Not done:** the pipeline wizards' layouts, which the maintainer wants gone through next, are untouched.

## Pipeline page and Data flow: a unit word in Inter, the lineage columns as tags (2026-11-25)

- **Found in** the 0.40.0 project review (#517), from screenshots, as possibly intended. Neither was: `.lineage-figure` set its whole phrase ("1,500 rows in 2 runs") in Geist Mono, where the rule is that only the numbers are; and a pipeline's page showed its lineage columns as one bare `.mono` span, where its key and cursor columns are `.tag.fit`, the rule for a column's name there.
- **Now** a Data flow card's figure puts each number in a `.mono` span and leaves the words to the card's face (`LineageDiagram`'s `Counted`), still `tabular-nums`; the button's accessible name is unchanged. The pipeline's page shows each lineage column as its own `.tag.fit`.
- **Left alone:** the wizard's review step, which lists the key, the copied columns and the lineage columns alike as mono text in its summary; that list is consistent with itself, and the issue was about the pipeline's page.
- **Not seen in a browser here**, where no stack could be started: checked by the components' tests. The guide's screenshots were not retaken; the difference in them is the face of two words.

## The sidebar's foot is who and which version; the rest is a menu (2026-11-26)

- **Asked for by the maintainer:** the foot of the sidebar was getting jumbled: the organization, the email, three links (the theme, Change password, Sign out) and the version, with an organization switcher about to join them (#526). It should show only the organization, the email and the version, with the rest in a popup, which is also where the switcher goes.
- **Now** the organization and the email are one button (`components/AccountMenu`) that opens a menu of the three actions; the version stays under it as text. In the rail the three icon buttons became one, Account, whose menu starts with the organization and the email, since the rail shows neither.
- **A menu, not a dialog or a Select:** `role="menu"` with `menuitem` rows, focus moved into it, the arrow keys going round its ends. It is placed and dismissed by `useAnchoredList` like every list opened from a control, and portaled to `<body>` because the sidebar's box cuts what overflows it (the rail is 56px wide). It therefore takes the page's theme, not the night's, as a rail link's tooltip and a dialog do.
- **Escape and Tab close only the menu**, with focus back on its button. Escape reaching the document would close the drawer behind it; Tab from a portaled menu would leave from the end of `<body>`, outside the drawer's trap.
- **A choice closes the menu before it acts** (the click's capture phase), so Change password's dialog hands focus back to the account button, or in the drawer to the menu button, as before.
- **Seen in Chromium** against the built app with the API's answers stood in: the open sidebar at 1440px in both themes, the rail at 1100px and the drawer at 600px, the menu open in each.
- **Not done here:** the guide's screenshots, which show the old foot, need a running stack (`npm run screenshots`); the three e2e specs that signed out or changed a password through the footer now go through the menu, and first ran in CI.

## Jobs: a list, a page with its runs, one form (2026-11-28)

- **Patterns reused, none added:** the list is the Pipelines list's shape, the page a detail card over a paged runs table whose rows open, the form `.form` with `.form-foot`. The schedule is `ScheduleFields` with `SLA_DRIVEN` taken out of its options.
- **Steps are a numbered list** in all three places (the page, an opened run, the form), one set of classes (`.job-steps`), so a step reads the same wherever it is. In the form each is a panel with Move up, Move down and Remove; no drag and drop, which needs a keyboard equivalent anyway and these buttons are it.
- **A SQL step's fields are a `fieldset`** named for its step, disabled as a whole without `jobs:sql`.
- **Below 640px** a step's number and controls share a line and its fields take the panel's width under them: beside the controls, a SQL box was about 100px wide.
- **Seen in Chromium** against the built app with the API's answers stood in: the list, a job's page and the edit form at 1280px in both themes, the page and the form at 390px.
- **Not done here:** no guide screenshot of Jobs, and no e2e spec; both need a running stack.

## Jobs: a flow, a page per run, and figures (2026-11-29)

From the maintainer's review of Jobs at 0.52.0: no picture of a job's flow, little on its page, no way to rerun from a failed step.

- **The flow is `components/JobFlow`:** an ordered list of groups, each a list of its steps, in Data flow's cards on its canvas. A column per group, left to right; the arrows between columns are `aria-hidden` SVG in the flex row, not measured lines, because a job is a straight sequence and needs no routing. Below 640px the columns stack. The same component draws a job (a pipeline that is not active is said) and a run (each step's status, rows and duration).
- **A job run has its own page** (`/jobs/:id/runs/:runId`, `pages/JobRun.tsx`), replacing the row that opened inside the job's runs table. A run now has an address an alert can link to, room for the flow and every attempt, and its two actions in the page head. The runs table's rows are links, first column the start time.
- **Whether a run can be retried is the server's `can_retry`,** shown as a notice saying what a retry does and a primary button. Who may press it is the job's `usable` (a retry is a run of the job as it is now), while Cancel stays the run's own.
- **The figures** over a job (last run, next run, usual duration, latest runs) and over a run are the Catalog pane's `.figure-strip`, with `Figure` moved to `components/`. "Usually takes" is the middle of the successful runs among the job's latest ten, which the server sends with the job's own page (`recent_runs`).
- **Waiting is a status in words:** a run still going with `waiting_since` shows as Waiting (`lib/jobs.jobRunStatus`), on the list, the job's page and the run's.
- **Overview** names the jobs that need someone, in a `Notice`, only when there are any. A ninth metric card was tried and dropped: the cards are a grid of four, and a ninth left a row of one.
- **A secondary button in a page head was primary.** `.page-head button` outweighed `.btn-secondary`; the secondary rule now names it. Only links had been secondary there before.
- **Seen in Chromium** against the built app with the API's answers stood in, at 1440px: a job's page (dark), a failed run's page (light), a running run's (dark), the list (light); and a failed run's page at 390px. `e2e/jobs.spec.ts` is new and was not run here, and no guide screenshot was retaken: both need a running stack.

## One diagram for Data flow and a job's flow (2026-11-29)

- **Asked for by the maintainer:** the two diagrams looked dated and unlike each other. Data flow measured its cards after layout and drew short curves across narrow gaps between cards of uneven height; a job's flow was a flex row with a loose arrow between columns. Shown first as a page running the component on sample data, then built as shown.
- **Now both are `components/FlowDiagram`.** Cards of one size, placed absolutely on the canvas; the lines an SVG over them, each from a dot on its card's edge to an arrowhead. `LineageDiagram` and `JobFlow` only say what is on a card and which lines there are.
- **The layout is worked out, not measured** (`lib/flowLayout.ts`). The old diagram read every card's box after each render and on every resize, and a line could lag a card that wrapped. Now only the canvas's width is read, to choose the cards' width and the gap between columns (`fit`); everything else is arithmetic on fixed sizes.
- **dagre does the placing** (`@dagrejs/dagre`, MIT, about 49 kB minified, pinned exactly). The columns are ours, so it is not needed for ranking; it is kept for ordering a column to cross fewer lines, which the one-pass `ordered` did less well, and for setting a card level with what it joins. A job's columns keep the job's order (`keepOrder`, as dagre constraints). React Flow and ELK were considered: the first brings pan, zoom and drag the pages don't need and its own look to undo, the second is over a megabyte and asynchronous.
- **Cards stay HTML.** Drawn in SVG a card loses its link, its button, its tooltip and its place in the reading order. Each column is still a list under its heading, in the order drawn.
- **A name is cut, not wrapped.** One card size is what lets the layout be worked out, so a long name ends in an ellipsis and `FullText` shows it whole; its link's name is still the whole name. This reverses "names wrap rather than being cut".
- **A run in flight is shown:** its card outlined in `--info`, the lines into it dashed and moving (`flow-move`, in the motion rule's *In flight* kind). A job run's lines into a step not reached are dotted in the plain line's ink: first drawn in `--border-strong`, they were lost on the canvas in both themes, which the maintainer caught in the preview.
- **Following a card** lights its path and quiets the rest, where before only the path changed. The cards off the path were first dimmed to 45% opacity, which took their names to about 4:1 and their second line to about 3:1 (Copilot's review of #563 measured it); they now lie flat on the canvas with their words untouched, and only the lines fade. A followed line keeps its tone, so a moving line still moves and a dotted one stays dotted.
- **A cut name shows on the keyboard's focus too.** `FullText` was the pointer's alone; it now also opens when the element it wraps takes focus and is cut, so a pipeline's link and a connection's button (wrapped whole) show their names to someone tabbing. A value in a table cell that takes no focus is as before.
- **Three more from Copilot's third pass** (2026-11-29). A card off the followed path keeps its outline: it had taken the divider's color, about 1.3:1 on the dark canvas and 1.1:1 on the light one, under the 3:1 a control's edge needs, and a failing card lost its red. A card's figures are cut with an ellipsis and shown whole by `FullText` instead of running past a narrow card onto its lines ("12,345,678 rows in 1,204 runs" is wider than a 216px card's inside); what the card joins gives way first, and a connection's button shows its name, pipelines and rows together. `fit` no longer leaves room for a gap when there is one column, so a job of one group gets a card as wide as a narrow canvas.
- **Queued is not running.** A job's step waiting for a worker or a retry's delay has no blue outline and no moving line, as on Data flow. A job's card lights the steps beside it only: every step is up or down the line from every other.
- **A job's flow no longer stacks below 640px;** it scrolls sideways in its canvas. Its cards carry "rows" where they said "rows read" and "rows affected": the Steps list under it says which.
- **Seen in Chromium** against the built app with the API's answers stood in, at 1440px in both themes: Data flow at both levels, a job's page, a running run's and a failed run's. `e2e/flow.spec.ts` and `e2e/jobs.spec.ts` were not run here, and the guide's Data flow screenshot was not retaken: both need a running stack.

## The guide's screenshots, retaken without the compose stack (2026-11-30)

- **All 24 were retaken** with `e2e/docs/screenshots.spec.ts`, unchanged. They were out of date since the organization left the sidebar's switcher (0.52.0), the set-times schedule joined the wizard and Data flow took the shared diagram.
- **The stack was real but not the compose file's:** two `postgres:16-alpine` containers named `db` and `demo-db`, started one after the other, and the migration, the seed, the API, the scheduler, a worker and Vite's dev server run from the working tree with the compose file's settings. The images could not be built where this was done. The data and the runs are real ones.
- **The browser was Chromium 1243,** the one installed there, through a config of its own that was not kept; `@playwright/test` pins a later build. No picture depends on it that was noticed.
- **Seen in them, not changed:** on the Organization page the required mark of **Name** sits on a line of its own under the label.
- **Still without a picture:** Jobs and Teams. The spec takes neither.

## A job's page shows its steps one way at a time; a run names its job in the list (2026-11-30)

- **Asked for by the owner,** after using the job's page: the flow and the Steps list said the same thing twice, one above the other, and a job of many steps pushed the schedule and the runs far down the page.
- **View: Diagram or Steps,** a `Segmented` as on Data flow, with the choice in the address (`?view=steps`; the diagram is the default and is never written). The part has one `h2`, Flow or Steps, with the switch at the end of its line. Unlike Data flow it is offered on a phone too: a job's flow scrolls sideways there, it is not replaced.
- **Steps stays a list, not a table:** a SQL step's text is shown whole under it, which a table row has no room for.
- **The Runs list names the job** in a column of its own, Job, after Pipeline, for a run a job started, from the run's own `job`. First built as grey words after the pipeline's name; the owner asked for a column or a right-aligned name, and a column was chosen: it lines the jobs up to be scanned, where words after names of different lengths start at a different place on every row. A phone's cards hide the column and say "job nightly" under the pipeline's name. It links to the job run, as the line in the opened row does, for someone who may view jobs. A run whose job was since deleted has a dash; its opened row still says so.
- **A held job says so** as a held pipeline does: the connection's pill and name on the Jobs list and the job's page, "When warehouse is resumed" for its next run, and Run now and Run from step disabled with the reason (the rule is `docs/decisions/engine-execution.md`'s). A retry on a job run's page is left to the server's refusal, shown where its other refusals are.
- **Restricted is magenta** (`--tag-magenta` on its 14% wash, the behavior tags' measured pair), everywhere the tag appears, not only on Connections: asked for by the owner, who passed over it as a grey tag. Not yellow or red: those are `--warn` and `--danger`, a fault's colors, and a restriction is none.
- **The Pipelines menu icon is the diagram's pipeline glyph** (an arrow moved along to a bar, `PipelineIcon`'s path): the three bars it replaces read as a list or a menu, and the same thing now has one glyph in the menu, on Data flow and on a job's flow. Two others were drawn for the owner to choose from (a flanged pipe section; three joined stages) and not kept.
- **Seen in Chromium** as the real pages with the API's answers stood in, in both themes. `e2e/jobs.spec.ts` was not run here: it needs a running stack.

## Words found wrong on a running stack (2026-12-01)

- **Found** by the review of the SPA on a running stack; the maintainer chose which to fix.
- **A retry is described by its group, never as "begins at step N".** `retry_step` is the first step of the group the run stopped at, and a retry leaves out the steps of that group that had finished: when the failed step was the group's second, the notice said "It begins at step 1" of the one step it would leave out, the run's page "Began at Step 1" and the job's list "a retry, from step 1". `retryText` says what is run again and what is left out; `firstRunStep` is the first step not Left out. Which of a group's steps had finished stays the server's to know (a capped step that still owes a part shows as succeeded), so the notice does not name them. `progressText` leaves out the Left out steps of the group it is on.
- **A retry's notice never says a step alone "runs again"** (from Copilot's third review of #576): a run canceled just after a step alone succeeded stops at that step, and the retry leaves it out. It says the step runs again unless it had finished.
- **A held step's badge is Waiting in the list as in the flow** (same review): `stepPill` is the one place it is decided. With Not started for a step ahead, the list showed a held `PENDING` step as Not started beside "Waiting: …".
- **"Waiting" means held until a person acts, nowhere else.** A step the run had not reached was Waiting too, in the same grey list as a step held by a paused pipeline. It is now Not started.
- **A run with no start time has not always "never started".** A run's `started_at` is set when it begins reading, after it has connected and prepared the destination (`executor`). One that failed while connecting read "queued, never started" in the Runs table and "not started" on a job's flow card, beside its Failed pill. Only a canceled run never started; the others "ended before it began reading", and the card says nothing where the status already does.
- **The wizard says "Pick a folder." for a folder source,** and its review lists the source's read settings (file format, Files per run) in the words the pipeline's page uses (`describeReadOptions`). They were chosen on the first step and shown nowhere before Create.
- **Left out:** refusing Files per run under `FULL_LOAD` in the wizard before pre-flight. The read schema has no way to say a setting depends on the read strategy; that is a new marker in the connector's schema and its contract, not a wording fix.
- **Delete on a pipeline that is a job's step** says why on the button and opens no dialog; the server's refusal stays. **The No access page** names the role (`role_name`); a custom role's `role` is its id.
- **A phone:** a page heading's actions wrap (`.page-head > .row-actions`): a job's five ran off a 390px screen with Run now cut.


## The key step offers the keys a table declares, and asks before taking any other (2026-12-02)

- **Why** (#580, #581; the engine's side is in `engine-data.md`): the step locked the primary key and offered nothing else, and on a view it took whatever was ticked.
- **A radio row, not a second table.** A table rarely declares more than a few keys, and each is named by its columns (`Primary key (id)`, `Unique key (region, number)`), so the choice reads in one line above the columns it then ticks. **Other columns** is in the same row and only for someone with `pipelines:override_key`: a choice a person can't make is left out, not disabled, because the reason would be the permission's name.
- **The warning sits where the key is picked** and gates Next with a switch, as the data-loss acceptance gates Create: the words say that rows sharing a key are merged into one with nothing said, and that a run stops when it finds two in what it reads. It names a view as a view.
- **The acceptance is not kept in the draft.** A reload asks again: it is a statement about columns the person is looking at, and the draft restores choices before the columns are read.
- **Change reads are hidden with the reason** while the key is unverified, as every other invalid combination is.
- **The pipeline's page says who accepted the key and when**, under Columns, and the audit log's Details say it in words.
- **Review, the same day (Copilot, PR 586).** Four findings changed the forms:
  - **The acceptance is for one key of one table** (`keyMarkOf`). The mark held only the kind and the columns, so a key accepted on one view was already accepted on the next view chosen with the same column names.
  - **`unverifiedKey` takes the schema's `not_null`.** A declared key with a nullable column ticked beside it passed in the forms and was refused by pre-flight, with no switch to accept it.
  - **The edit form withdraws a stored acceptance the table now proves** (`keyProven` sends an explicit null). Kept, it went on refusing the change reads the form had begun to offer.
  - **Rows per run is hidden with its reason** while the key is unverified, as change reads are, and a cap typed before the key was chosen is not sent (the engine's rule and why: `engine-data.md`). Until the schema is read, or when it can't be, the edit form goes by the pipeline's stored acceptance (the second review: it offered a cap the server then refused).

## A job's parameters: defined on the form, asked for at Run now, shown on the run (2026-12-02)

- **The form** has a Parameters part above Steps (first put after them; the owner moved it, since parameters belong to the job and are defined before a step uses them), its description short sentences with the example as a code line: a row each of name, type and default, editable only with `jobs:sql`. Without it the list is shown and not sent, so the job's stay as they are; the API would refuse a changed list.
- **An empty box is NULL,** in the form and at Run now. An empty text can't be given: nobody asked for one, and a third state per box would need a control of its own.
- **Run now opens a dialog only for a job with parameters,** each box starting at its default, and sends only the values that differ. A job without them still starts at once.
- **Whether text is a value of its type is the server's to say** (`parameters.canonical`): the SPA checks only names and the 256-byte limit, which are paired constants. A second copy of the date and number rules would drift.
- **The run's page** lists the values the run was queued with, and under each SQL attempt the values it ran with, as lines of `{{ name }} = value`.
- **What a step can name is a dialog under its SQL** (asked for by the owner the same day): a button, Available parameters (first labeled Values it can name, which the owner found meant nothing), opens the run's values, the job's parameters and each earlier step's, every one as it is typed for that step. A named button and not an ⓘ: field help moved under the field on the Harbor board, and this list is too long for a line, which is what a details dialog is for. It lists only steps that finish before the step, so what it shows is what the save accepts.

## A pipeline's page rates its runs, and shows runs or charts (2026-12-05)

- **Why:** the owner asked for a way to gauge a pipeline's throughput on its page and to see when it has slowed. The page had the time each run took and the rows it read, in two charts, and nothing that put them together or compared a run with the ones before it.
- **Rows per second is the rows read over the time worked** (started to completed), the queue left out: a wait for a worker is not the pipeline's speed. A run that worked under five seconds is not rated, since connecting and preparing dominate it whatever its rows; a pipeline of only such runs has no rating, and the chart says so.
- **A run is compared only with its own pipeline's earlier runs:** Trend is the median of the 20 rated runs before it (five at least), so one odd run moves nothing and a slowly growing table moves its trend with it. An Anomaly is a run under 60% of its trend. Only the slow side is marked: nobody asked to be told a run was fast. These numbers are the first guess, with no deployment's history behind them.
- **The words are the owner's:** Rows per second, Trend, Anomaly, and Timing with Queued, Read, Staging and Merge. The notice is headed "Throughput anomaly", since "Anomaly" alone does not say of what.
- **Worked out in the SPA** (`lib/throughput.ts`) from the successful runs the page already asks for, 50 in place of 30 so the oldest run charted has runs before it. An alert on an anomaly would need the same rule in the engine; it was offered and not asked for, and is the reason to move the rule there rather than copy it.
- **View: Runs or Charts** (the owner's idea, with three charts now on the page), as a job's page has Diagram or Steps: `?view=charts`, Runs the default, since a failed run's error is what the page is most often opened for and the anomaly notice stands above either view.
- **A radar chart of the stages was asked about and advised against:** four axes that add up to a whole are a share, and a radar's area misleads at so few. The Timing card has one bar of each stage's average share instead, weighted by time. The owner then asked for the queue in it.
- **Queue wait is on Processes, not Overview or a pipeline's page:** "do I need more workers" is a question about the deployment, answered beside the workers. This adds the first history to a page the owner had kept to live status on 2026-12-03; it is read from the runs, with no new table.
- **From the first review of PR 609,** three faults, each real:
  - one run with Read and Staging made Extract vanish from every older run in the window, bar, table and shares alike. A window holding both kinds now draws Extract too (`timingSeries`), and a run has Extract or the two, never both; Extract goes when the last run without them leaves the window;
  - the first anomaly after the upgrade compared Read and Staging with runs that had only Extract, skipped both and could blame the merge for a small rise. `slowdown` names no stage unless every stage of the run has earlier runs to compare with;
  - Queued ran to `started_at`, which a run writes after connecting and preparing. It ends at the claim (`claimed_at`) now, and that time is in no segment, as the guide already said of connecting and preparing.
- **From its second review,** two faults fixed and one left: the note under Throughput spoke of the 20 runs read only for their trend (it is of the charted runs now, each carrying the size of its own baseline), and called every unrated run short when a run that read no rows is unrated too, however long it worked. Left: the page reads 50 successful runs, so a pipeline with many unrated runs between rated ones can have fewer than five in reach and no trend. Paging back until 20 rated runs are found has no bound on a page load; a read of rated runs belongs in the API, with the rule, if an alert is ever built. The guide says so.
- **Not done:** retaking the guide's screenshots of the pipeline's page and Processes.


## The trend reaches back through rated runs (2026-12-05)

- **Why:** the limit left by the section above. A pipeline whose incremental runs mostly read nothing had fewer than five rated runs among its last 50 successful ones, and showed no trend. The owner asked for it to be fixed.
- **What changed:** the run lists (`/runs`, `/pipelines/{id}/runs`) take `min_rows` and `min_seconds`, two filters as `status` and the queued times are. The page asks for the last 30 successful runs to chart and, apart, for the last 50 successful runs with at least a row and five seconds of work (`RATED_WINDOW`); `lib/throughput.ts:withRated` puts the two together, and `rated` reads the result as before. Every run charted has the 20 rated runs before it whenever the pipeline has that many.
- **Two filters, not a `rated` flag or a route of rated runs.** The rule (what is rated, the trend, an anomaly) stays in `lib/throughput.ts` alone: the page sends its own `MIN_SECONDS` as `min_seconds`, so the API holds no second copy of the five seconds to keep in step. If an anomaly alert is built the rule moves to the engine whole, as the section above says, and the page can ask for its answer then.
- **A run's seconds are counted in SQL** (`api/runs._worked_seconds`), by one expression on PostgreSQL and another on SQLite, which the API's tests run on; `tests/connectors/test_run_list_filters.py` holds PostgreSQL to the same answer. A run with no start or no end has no seconds and passes no floor, zero included.
- **When the rated runs fail to load,** the charts draw with the trend of the runs charted alone, and the failure is said in its own error slot.
- **Cost:** one more request with each read of the page. It reads the pipeline's successful runs newest first until 50 pass, so on a pipeline with very few rated runs it reads the whole of what retention keeps; so does the list's own `total`, as for every filter.

## The guide's screenshots get a charts picture (2026-12-05)

- **All 25 were retaken** on a stack run from the working tree, as on 2026-11-30: the pipeline's page (its charts became a view of their own), Processes (the queue wait) and the wizard's schedule step were out of date.
- **The script had stopped working:** it waited for "View as table" on the pipeline's page, which is in the Charts view now. It shoots the run history there, and the charts apart (`pipeline-charts.png`).
- **The charts are of a table the script makes,** `src.demo_shipments`, 1,500,000 rows: the demo's own tables load in under a second, so none of their runs is rated and Throughput would be an empty card. It is made by a job's SQL step, since the script reaches the stack only through the API, and the job is deleted once it has run. Seven full loads of it give the last two a trend.
- **Processes** is taken whole and waits for the queue wait, which is asked for apart.

## A read setting's number box shows its number (2026-12-07)

The maintainer typed 1000000 into Documents per run and could not see it whole. A source's whole-number read settings (`ReadOptionFields`: Cosmos DB's Documents per request, Ranges read at once and Documents per run, a folder's Files per run) used `input.short`, the 72px box made for a character or two: beside the stepper it has room for 28px of text, four digits. They take up to ten (2147483647, 76px at the widest).

- They are `input.whole-number` now, 128px: room for 84px of text. One width for all of them, whatever each one's maximum, so the boxes listed together line up.
- **Left as they are:** the other `input.short` boxes hold what fits (Retries after a failure, at most 10; a connection's Runs at once, at most 1000, 27.6px of text in the 28px there is), and Rows per run and a schedule's custom duration are as wide as their field.

## Runs are filtered by rows and by seconds (2026-12-08)

The run lists had taken `min_rows` and `min_seconds` since the throughput trend needed them (2026-12-05), with nothing on screen that set them. The maintainer asked for both as filters.

- They are two number boxes in `RunFilters`, **Min rows** and **Min seconds**, after Status, so the Runs page and a pipeline's own runs both have them. Each is in the address (`min_rows`, `min_seconds`), as every filter is, and Clear filters clears them.
- A floor is a whole number up to the API's largest (`MAX_RUN_FLOOR`, paired with `_MAX_FLOOR`). The box takes no keystroke that would make it anything else, and an address that holds anything else is read as no filter, as a page that is no number is the first: the list is never asked for something the API answers with a 422.
- The list is asked on every keystroke, latest answer wins, as a name filter's is.
- **What the floors mean is the API's:** rows are the rows a run extracted, and seconds run from a run's start to its end, so a run still going, or one that never started, has none and is left out while Min seconds is set. The guide says so. Not said on the page.
- **Left out:** a maximum, a filter on rows written, and the same filters on a job's runs.

## A destination's choice an existing pipeline may change is on the edit form (2026-12-08)

SQL Server's lock is the first target setting marked `x-editable` (why: `engine-data.md`, the same date). The wizard needed nothing: it already draws every choice in a destination's `target_schema`. The edit form now draws the editable ones under the route, where a source's editable read settings are, through the one field both use (`TargetOptionField`, taken out of `TargetFields`). It sends `target_config` only with a choice the user changed, and a pipeline saved before the choice existed shows the default, which is what its runs use. The pipeline's page lists a target setting only when it is stored, as before: it asks for the connector catalog only for a pipeline that has such settings.


## Read, write and delete strategies are shown in words (2026-12-08)

Reverses "stay as their enum names — they are the technical vocabulary the wizard teaches" (UX-25, above). The maintainer saw `FULL_LOAD` and `MERGE` on the tags beside schedules that had been in words since 2026-11-26, and asked for the same.

- One list, `lib/behaviorTags.ts:behaviorName`, beside the tones: Full load, Incremental, CDC, Change tracking; Append, Merge, Replace; Ignore, Soft delete, Hard delete; Stop, Rebuild. CDC is the name people know it by and stays. A value with no words is shown as it is.
- It is used wherever one reaches the screen: the tags on the Pipelines list, a pipeline's page and the wizard's review, the option cards (no longer monospace, as a schedule's card is not), "Not offered here", and the sentences that name one (`matrix.ts`' and `behavior.ts`' reasons, the CDC notice, the cursor prompt). The Pipelines list sorts Read and Write by the words.
- The catalog's description of Full load, which the cards show, says "Replace" too.
- **Not changed:** the API's values and its refusals (`validation.py` names the enum, and a refusal is shown as sent), pipeline files, and the guide, which names the values a file and the API take and says once that the screen uses words.


## A table's schema changes are on the Catalog (2026-12-09)

Follows the schema history (`engine-data.md`, the same date), which is on a pipeline's page. The maintainer asked for it where the table is looked at.

- **No lookup by table.** A destination table has one pipeline (the duplicate-target refusal), and the Catalog's answer for a table already names it, so the pane asks for that pipeline's history (`GET /pipelines/{id}/schema-changes`). A route by connection, namespace and table would have been a second way to ask the same thing. What follows from the history being a pipeline's: a pipeline deleted and made again on the same table starts with none.
- **The latest ten, never paged.** The Catalog's chosen table is state, not in the address, so paging there could not live in the address as every paged list's does. The pane lists the latest `LATEST_CHANGES` under Columns; a longer history says how many there are and links to the pipeline's Schema view. "Pipeline created" is the end of the history, so it shows only when the whole history is in sight.
- **One table for both pages:** `components/SchemaChangeTable` holds the rows, taken out of `SchemaHistory`; each page gives it its own way to a run. The Catalog's **View run** is a link to the pipeline's page (`?run=`).
- **Permission:** the history's route needs `runs:view`, which the Catalog's does not, so the section is asked for and shown only with it.
- It is read again with the table (Refresh), as the pipeline is: a run since then may have changed the table.
- **Seen and left:** a change names a type as the source does (`character varying(32)`), the Columns above it as the database does (`varchar(32)`).
- **Not run:** Firefox, Safari, e2e. Looked at in Chromium at 1440px, light and dark, and at 390px, over a stand-in for the API.


## Overview has a window, and run lists a range of days (2026-12-10)

The maintainer asked for a window on Overview's recent runs with a chart of run counts tied to it, 15 rows a page, a range of days in place of Min rows and Min seconds, and Source and Destination in place of the Pipelines list's Connection (issues 638, 639).

- **One window for the cards, the chart and the list** (1 hour, 4 hours, 24 hours; 4 hours unless chosen), in the address (`?window=`) as every filter is, not kept with the account. A card counting "all time" beside a chart of four hours would read as a disagreement.
- **The counts are the server's** (`GET /runs/counts`, `api/runs.run_counts`): a page of runs can't be added up into a chart. Bars are whole clock steps of 5 minutes, 15 minutes or an hour, by `queued_at`, so a bar's edges don't move between two reads; the window therefore starts at the first bar's start (the answer's `since`), up to one bar earlier than the hours named, and the list is asked from `since` so the count and the list agree. A run is counted by how it stands now. The answer also carries the newest run's time, for the empty window ("The last run was queued …") and the first-run card.
- **The chart is in the status colors** (`--ok`, `--danger`, `--muted`, `--info`), an exception to `--chart-1…7`: its series are the outcomes the badges on the same page color. Legend and "View as table" as every chart.
- **Recent runs is paged** and holds every run of the window. It no longer links to the Runs page for more: that page's range is whole days and can't say "the last 4 hours".
- **15 replaces 10** in the page sizes (15, 25, 50, 100), for every paged list.
- **From and To are whole days of queued time**, the browser's days, both included, as the Audit log's are. The two share `components/DateRange` and `lib/days.ts`. A native date box shows no way to empty it, so each end has a Clear button while a day is picked (the maintainer's ask, the same day).
- **`min_rows` and `min_seconds` stay in the API.** Issue 639 advised removing them; a pipeline's charts ask for their rated runs with them. Only the boxes, `runFloor` and `MAX_RUN_FLOOR` left the SPA, so the pair with `_MAX_FLOOR` is gone.
- **Source and Destination** each list the connections the listed pipelines use on that side, and together give the pipelines between a pair. `connection` (either side) stays for the Connections page's count link, which means either side; it has no picker and is said in a line above the list.
- **Left out:** job runs in the chart (it counts pipeline runs, as the cards do), a custom window, and the range of days on a job's runs.
- **Not run:** Firefox, Safari. Looked at in Chromium at 1440px and 390px, light and dark, over a stand-in for the API.

## A tooltip that never showed (2026-12-23)

The `e2e` job failed twice running, on `master` and on release PR 665, at `rail.spec.ts`: the Connections link hovered, no tooltip. Hours earlier `actions.spec.ts` had failed once on Pause focused with Tab, no tooltip, and passed on a re-run. Both are faults of `components/Tooltip` a person can meet, not of the specs, so the specs are unchanged.

- **Hover: `onMouseOver`, not `onMouseEnter`.** React makes its enter and leave events from the `mouseout` of the element the pointer left; a `mouseover` that arrives from another element React drew is ignored, on the grounds that the `mouseout` will come. When the element under a resting pointer is removed, no `mouseout` comes, and the next thing hovered gets no enter. After signing in the pointer rests where the Sign in button was, which on Overview is the chart's card; since 2026-12-23 that card is a skeleton card first, replaced when the counts answer. Replayed in Chromium against the built app with a stand-in for the API: 5 of 30 sign-ins showed no tooltip (the events seen: `mouseover` on the link with the chart grid as its `relatedTarget`, and nothing else), 0 of 140 after the change. `FullText` had the same fault and takes the same change; both ignore a `mouseover` whose `relatedTarget` is inside the anchor, since the event fires again at each of the anchor's own children and would reopen a bubble put away with Escape (a review finding).
- **Scroll: only one that moved the anchor closes the bubble.** The bubble closed on any scroll event anywhere. Replayed the same way, a pipeline's page lost its tooltip once in 590 loads, and the events of that one were the focus on Pause and then a scroll event at the document, which closed the bubble the focus had just opened. What scrolled the document was not found: it did not happen again with the scroll's place logged. A scroll's event arrives a frame after the scroll, and `useAnchoredList` already holds the rule for a `Select`'s list that this takes: the anchor's place when the bubble was placed is compared at the scroll, and a scroll that left it there closes nothing. If the scroll that was seen did move Pause, this is not its fix, and the spec will fail again.
- **Not run here:** the e2e specs themselves (CI is their run), Firefox, Safari.


## The web app's findings of the whole-project review (2026-12-28)

A review of the whole code base on 2026-12-24 listed faults of the web app that a person meets and the tests did not. Each was given a test that failed before its fix.

- **A poll waits for the one before it.** Each request supersedes the last (`useLatestRequest`), and polls went out every 3 seconds whatever had answered: with an API slower than that, every answer was discarded and a run's page showed nothing new. `usePolling` now holds the next poll until the promise `refresh` returns has settled, or 330 seconds have passed, so an answer that never comes can't stop the page. That is longer than nginx waits for the API (300 seconds): at a minute, answers that took 75 seconds were each discarded again.
- **Boundaries.** A file of an older version is gone after an upgrade, so a page left open failed to load its charts, and React took the whole app off the page. The page and each chart have a boundary of their own, whose notice offers Reload: `lazy` keeps a failure, so trying again in place would show the same one.
- **Dates.** A native date box gives a whole date for each digit of the year (`0002-…`, `0020-…`), which was put in the address and asked for, and the box was then given back what the list made of it. `DateField` holds what is typed until the year has its four digits.
- **Filters by name** lost keys and the caret. The filter is held in the address, which changes in a transition; React put the old value back in the box until it did. Typed at a browser's full speed in Chromium, "ordrs" became "s". `NameFilter` holds the text until the address catches up, and a change made elsewhere (Clear filters, Back) wins.
- **A box that shows what isn't applied holds the save.** A custom interval, a retry count and Rows per run said at most "this value isn't applied" and let Save send the value from before. The block names the box. An emptied custom box counts unless a choice beside it holds, since nothing on screen then says what would be saved.
- **Shown defaults are not saved.** A connection saved without `encrypt` showed it off, while the connector's default is on. The form shows the default and leaves the setting unset: written in, it is a changed setting, which asks for every secret again.
- **The wizard's draft keeps the settings the server found** beside those the user changed (`readOptionsRead`). Restored from the changes and the fields' defaults alone, a file separated by semicolons was read again by commas.
- **A rotated key says what it lost.** Rotating drops the restricted connections whoever rotates may not use (`api_keys.rotate_key`). The dialog says so before, and how many after, by comparing the two lists.
- **A status filter means the status the row shows:** Paused and Disabled on Pipelines include a pipeline its connection holds.
- **`cursor_text` on a pending restart**, as a restart point has: the notice showed a bigint past 2^53 rounded.
- **Not run:** Firefox, Safari, the e2e specs (CI is their run). Looked at in Chromium at 1280px, light, over a stand-in for the API.
