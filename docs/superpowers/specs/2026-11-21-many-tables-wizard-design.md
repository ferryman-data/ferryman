# Pipelines for many tables at once (#426)

A pipeline is one table, and the wizard makes one pipeline per pass. Loading a warehouse means
whole schemas: 50 or 200 tables is that many passes. This adds a second path through the wizard
that takes several tables of one source and makes a pipeline for each, with the destination,
behavior and schedule set once.

It is a change to the SPA only. No route, schema or engine code changes.

## Settled with the maintainer (2026-11-21)

- **One pass is one source and one destination.** One source connection and one of its schemas,
  one destination connection and schema. Each ticked table gets its own pipeline, writing its own
  table. A second schema is a second pass.
- **Tables are ticked by hand.** A name filter and "Select all shown" make a large schema a few
  clicks. Nothing is picked automatically.
- **One shared setup per pass:** one read strategy, write mode, delete setting, type-change
  policy, lineage choice and schedule for every table ticked. No per-table strategy in this
  version. A mixed schema takes two passes; tables that already have a pipeline are disabled in
  the list, so the second pass shows what remains.
- **A table that can't take the shared setup is left out,** with the reason shown. Never a
  fallback strategy.
  - No primary key at the source: left out.
  - `INCREMENTAL` takes one cursor column name for all; a table without that column is left out.
  - A pre-flight problem: left out with pre-flight's own message.
  - Data loss (#264) is listed per table, with one acceptance covering the list shown.
- **One `POST /pipelines` per table, sent by the browser,** with a result per table. No bulk
  route and no all-or-none.
- **Names** are the wizard's existing default (`suggestName`: `<schema.table> → <destination>`).
- **No staggering of first runs.** The review step says how many first runs will queue.
- **Built as a sibling flow** (below), not as a mode inside `Wizard.tsx`.

## Goals, and what it is not

- **Goal:** a schema of tables that share a setup becomes pipelines in one pass, and the user
  sees for every ticked table whether a pipeline was made and, if not, why.
- **Not in it:** per-table strategy, key, columns or target name; several sources or
  destinations in a pass; a lasting group of the pipelines made (#211 and #213 each define their
  own grouping); editing many pipelines at once; folder sources.
- **It would be a failure if:** a table were silently skipped or silently given another
  strategy; a pipeline made here differed from the one the single-table wizard makes for the
  same choices; or the single-table wizard's behavior changed.

## Approaches

1. **A sibling flow that reuses the step components (chosen).** A second component,
   `wizard/ManyWizard.tsx`, with its own state, reusing `BehaviorStep`, `ScheduleFields`,
   `RetryFields`, `RunTimeoutField`, `TargetFields` and `DataLossRows`. `Wizard.tsx` is built
   around one `stream` (its columns, key, cursor, draft, pre-flight and `blocker`), so it stays
   as it is but for the changes listed under "What `Wizard.tsx` gives up". To the user it is
   one wizard with a switch.
2. **A mode inside `Wizard.tsx`.** One component, but nearly every derived value and effect
   would branch on one table or many, in a 1,142-line file with a 2,452-line test. Rejected: the
   risk is to the path every pipeline is made through today.
3. **A bulk route in the API.** Rejected with the maintainer: create connects to nothing and is
   cheap, a bulk route is a second way to make a pipeline, and #425 needs per-pipeline create
   with per-item results anyway.

## The page

`/pipelines/new` stays the page. `?tables=many` shows the many-tables flow; without it, the
wizard as today. `PipelineNew` reads the parameter and renders `Wizard` or `ManyWizard`.

Above the wizard's card, a `Segmented` control named "Tables": **One table** | **Several
tables**. Changing it changes the parameter and starts that flow from its own draft: the two
flows share no state. The page renders it, not either wizard (changed while building: inside a
wizard it was replaced along with the wizard on a change, and the focus on it was lost).

### Steps

`Route → Behavior → Schedule → Review & create`, in the same `ol.steps`, with `?step=N`, the
heading focused on a step change, and the same actions (submit, then Back, then Cancel).

**1. Route**

```
Source connection *   [ warehouse-src (PostgreSQL)   v ]
Schema *              [ src  v ]

Tables *                                 Name [ ord        ]
[x] Select all 3 shown                            2 selected
[x] orders
[x] order_items
[ ] order_audit
[-] customers      Pipeline already configured: customers → dwh

Destination connection *   [ dwh (Snowflake)  v ]
Schema *                   [ RAW  v ]
(the destination's other target settings, as TargetFields shows them, without the table name:
 an optional prop on TargetFields leaves out the table field and its "already writes" line)
```

- The source list shows disabled, as an unusable connection is shown today, a source whose
  streams are folders (`browsable_streams`: "Folders are set up one at a time") and any other
  source with a `read_schema` (Cosmos DB, whose `json_columns` decides what a column is: "Its
  read settings are chosen one table at a time"). So this flow never sends `read_config.options`.
- The table list is a new component, `wizard/TablePicker.tsx`: a `fieldset` with its legend, a
  `NameFilter`, a "Select all N shown" box (checked, unchecked or mixed), a count of the
  selected, and one checkbox per table in a scrolling box. A table that has a pipeline is listed,
  disabled, with the note the single wizard gives. Loading and empty follow `listStatus`
  (skeleton, then "Nothing to read in this schema").
- "Select all shown" ticks only what the filter leaves and can be ticked; selected tables the
  filter hides stay selected, and the count says so.
- At most 200 tables a pass (my call: each costs two connections to the source in the checks).
  Past it, Next is blocked with the reason, and "Select all shown" ticks nothing more than fits.
- The destination's schema and target settings are chosen once. No table name field: each
  table's is the default.
- Next is blocked, with `blocker`'s words, until there is a source, its schema, at least one
  table, a destination and a destination schema that exists (or is created, as today).

**2. Behavior**

`BehaviorStep`, with two optional props added for this flow (a label per cursor choice, and a
loading text for the cursor `Select`); the single wizard and the edit form pass neither and
render as before. What it is given differs:

- The read strategies offered are the source connector's `supported_strategies`. A table that
  can't be read that way is found in the review, not here.
- The cursor's choices, for `INCREMENTAL`, are the column names of the ticked tables, each with
  how many of them have it ("updated_at: 31 of 40 tables"), most common first. They come from
  the per-table schema reads (below), so the cursor `Select` says it is loading until they have
  all answered. A table counts as having the column only if its schema answer lets it be a
  cursor (`cursor_columns`, when listed).
- The row cap, type-change policy, lineage columns and the CDC prerequisites notice are as today.

**3. Schedule**

`ScheduleFields`, `RunTimeoutField` and `RetryFields`, as the single wizard's last step shows
them, without the name field or the review.

**4. Review & create**

```
40 tables: 36 ready, 4 left out

Table            Pipeline                      Writes to          Result
orders           src.orders → dwh              RAW.ORDERS         Ready
order_items      src.order_items → dwh         RAW.ORDER_ITEMS    Ready
audit_log                                                         Left out: no primary key
events                                                            Left out: no column updated_at
...

[data loss, if any: one Notice, each table's columns under its name (DataLossRows), one switch]

36 first runs will queue as soon as the pipelines are created, and run as workers are free.

[ Create 36 pipelines ]  Back  Cancel
```

- A list card: `table.grid` in a `.table-scroll`, with a `ListFoot` count. Below 640px it is
  cards with `data-label`s, as every list is.
- While checks are out, a row says "Checking…" and the summary line counts what has answered;
  the submit is blocked with "Checking N tables…".
- The line about first runs shows for a scheduled type only (`FIXED_INTERVAL`, `SLA_DRIVEN`).
- Create is blocked while checks are out, when nothing is ready, and until data loss is accepted.
- After Create is pressed the same list shows each row's outcome as it lands: "Creating…",
  then **Created** (the pipeline's name becomes a link to its page) or **Failed:** the API's
  reason. The actions become **Done** (to `/pipelines`) and, if any failed, **Retry failed**.
  A row left out stays as it was.
- Leaving mid-create keeps what was made; the next pass lists those tables as already
  configured.

## What happens per table

Everything below is per ticked table, keyed by its name.

**Schema read.** `GET /connections/{id}/streams/{stream}/schema`, started when Route is left,
four at a time, kept for as long as the source, schema and table are the same. A failed read is
a result of its own ("Couldn't read its columns: <reason>") and can be tried again from the row.

**Fit, in this order; the first that holds is the reason shown:**

1. the schema read failed;
2. no columns;
3. no primary key at the source (`primary_key` empty);
4. `INCREMENTAL` and the cursor isn't a column it can follow;
5. `CDC` and the schema answer says `cdc: false`;
6. no free target name that fits the destination (below);
7. a pipeline with its default name already exists (below);
8. pre-flight's error, in its own words.

**Target names are given out over the whole selection, in list order.** A table takes its plain
default name if that fits the destination (its length and its `pattern`) and is free, else the
`<schema>_<table>` fallback under the same test, else it is left out, naming what holds the
name. Free means: no existing pipeline writes it, it is not the source table itself, and no
table earlier in the list has taken it (two names the destination folds to one). So of two
ticked tables that would write one table, the later is the one moved or left out.

**Pipeline names.** The default name is checked against the organization's pipelines
(`GET /pipelines`, when the user holds `pipelines:view`) and against the names given out earlier
in the list. A clash is left out with "A pipeline named … already exists: create this one on its
own to name it". Without `pipelines:view` there is no list to check; the clash is then the API's
409 on that row, and "Retry failed" will fail on it again, which its reason says.

**What is sent.** For a table that fits, the body is what the single wizard would send for the
same choices: the source's own key, every column (no `read_config.columns`), the cursor for
`INCREMENTAL`, the source schema when the connection doesn't fix it, the default target table
(with the `<schema>_<table>` fallback when the plain name is taken), and the shared behavior and
schedule.

**Pre-flight.** `POST /pipelines/validate` per fitting table, four at a time, on the review
step, asked again for a table only when what it would send changed. A pre-flight that couldn't
run counts as ready, with the single wizard's warning said once above the list. `data_loss` is
kept per table and sent back as that pipeline's `acknowledged_data_loss`.

**Create.** One `POST /pipelines` after another, in list order. A second press does nothing
while a pass is out. "Retry failed" sends only the failed rows again.

## Shared code, so there is one rule

The single wizard works these out inline. They move to pure functions that both flows call,
with the single wizard's tests still passing unchanged:

- the default target table and its fallback, and the problems a target can have
  (`targetProblem`'s checks);
- `read_config` and the create/validate body;
- which read strategies, write modes and delete settings are offered and why not
  (`readReason`, `writeReason`, `deleteReason`), and the two corrections that move a choice off
  an option no longer offered, as one hook both flows use. `PipelineEditForm.tsx` has its own
  copy of those corrections today and keeps it: that duplication exists already and is not this
  change's to remove.

Where they live (`wizard/route.ts` or similar) and their exact shape are the builder's.

### What `Wizard.tsx` gives up

It calls those shared functions and that hook instead of its inline copies. No behavior
change. (The "Tables" switch was planned inside it too, and went to the page instead.)

Nothing else in it changes, and its draft stays its own.

## State, draft and requests

- Only what the user chose is state: the source, schema, ticked tables, destination and its
  edits, the behavior and schedule choices, and the data-loss acceptance. Everything else is
  derived in render.
- A change of source or schema clears the ticked tables and the kept schema answers, in the
  handler.
- The draft is its own `sessionStorage` entry, under the same rules as `wizard/draft.ts`:
  type-checked on load, kept with its maker's id, cleared on Create and Cancel. It restores
  choices, never schema answers or check results.
- Requests for a pass that is no longer current (the selection, source or setup changed) are
  ignored when they land. Each kind of request has its own error slot.
- The data-loss acceptance holds for the list shown: a changed list asks again.

## Permissions

The route's guard is unchanged (`pipelines:create`). The flow uses the same calls as the single
wizard, so it needs nothing more.

## Tests and docs

- Unit tests for the shared functions, `TablePicker`, and `ManyWizard` (selection and its limit,
  each left-out reason, the cursor's choices, data-loss acceptance, create outcomes and retry,
  a draft restored).
- An e2e spec against the demo database: tick two tables, create, and find both pipelines.
- `docs/site/using.md` gains the flow; `web/CLAUDE.md` its rules; `docs/decisions/web.md` a dated
  section; the guide's screenshots if a screen they show changed.
- #426 closes. #464 (replication slots) and #465 (runs per source) stay open and are linked from
  the decision record.

## Left to the builder

- The names and shapes of the shared functions and of `ManyWizard`'s internal state.
- How the pool of four requests is written, and how a stale pass is told from the current one.
- The exact words of each left-out reason, in the SPA's existing voice.
- Whether the review list reuses an existing table component or is its own.

## My calls, not the maintainer's

- `?tables=many` on the existing page, and the switch above the steps.
- The 200-table limit, and four requests at a time.
- The cursor offered as a list of the tables' column names with counts, not a typed name.
- Create in sequence, not in parallel.
- A pre-flight that couldn't run counts as ready, as in the single wizard.
- A source with read settings of its own (Cosmos DB) is not offered here, like a folder source.
- A clash of default pipeline names is found before create when the pipelines can be listed, and
  the table left out; no per-row rename.
- Target names are given out in list order, so the later of two clashing tables moves or is left
  out.
- `BehaviorStep` and `TargetFields` gain optional props; no copies or wrappers of them.
- The option-narrowing rules and their corrections become shared code, which widens the change
  to `Wizard.tsx` a little past the two first planned.
- The many-tables flow keeps a draft of its own.
