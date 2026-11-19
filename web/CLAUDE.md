# Web (React SPA)

Rules for `web/`. The reasons behind them, and the history of each page, are in `docs/decisions/web.md` and `docs/decisions/design-system.md`; read them before changing or dropping a rule.
The original product design is `docs/superpowers/specs/2026-06-01-dataroute-api-and-ux-design.md`: history, superseded wherever these rules or the decision records differ.

## Commands

```bash
npm run dev            # Vite on :5173; proxies /api (prefix stripped) to :8000, or VITE_API_TARGET
npm run lint           # ESLint, then Stylelint on src/**/*.css; must stay clean
npm run format         # Prettier with web/.prettierrc; run before committing (CI runs format:check)
npm test               # vitest
npm run build
./check-image.sh       # the production nginx image (Dockerfile --target web) against a stub API
E2E_BASE_URL=http://localhost:5180 npm run e2e   # Playwright specs (e2e/) against a running stack
E2E_BASE_URL=http://localhost:5180 npm run screenshots   # the guide's screenshots, from a fresh stack (docker compose down -v first)
```

## End-to-end specs (`e2e/`; why: `docs/decisions/testing-ci-branching.md`)

- **Fixtures:** import `test` and `expect` from `e2e/fixtures.ts`, never from `@playwright/test`. Its auto fixture fails every spec on an uncaught page error or a 5xx from `/api`.
- **Data:**
  - A spec creates what it uses under `uid(...)` names, set up through `apiAs`/`createConnection`/`createPipeline` (`createFailingPipeline` for one whose runs fail) unless the form itself is under test, and relies on nothing but the seeded users and the demo database.
  - A spec that changes something every spec shares (the organization's name) puts it back in a `finally`; one that changes a password changes a user it made, never a seeded one.
  - Every destination connection points at the same database, so each pipeline writes its own table: the duplicate-target check compares every pipeline writing that database, whichever connection it uses.
- **Locators:**
  - Find elements by role and accessible name, as a user would. Never by CSS class.
  - A locator that can't find something by role is an accessibility finding: report it.
  - An element hidden from assistive tech on purpose (the tooltip bubble, whose text is its trigger's description) is found by `data-testid`, as the dialog backdrop is.
- **Timing:** wait for the thing you assert on; before asserting absence, wait for the page that would show it (`No access`, then no `Users` heading).
- **After a click that navigates,** wait for the new page's `h1` before acting on it. The router renders the new page in a transition, and until then a locator the old page also matches (a `Name` field) acts on the old page.
- **Sign-in:** signed out, every path shows the sign-in form, and signing in keeps the path; there is no `/login` route. The stack runs without single sign-on, so no spec covers it.
- **Retries:** there are none. A spec that passes on a second try has a cause; find it.
- **CI:** CI runs the specs on the production web image (`docker-compose.e2e.yml`). `@playwright/test` is pinned exactly, because its Chromium build is tied to the version.
- **Screenshots:** the guide's screenshots (`docs/site/screenshots/`) come from `e2e/docs/screenshots.spec.ts`, never by hand. Retake them (`npm run screenshots`) when a screen they show changes. The main config ignores `e2e/docs/`, and CI never runs it.

- Never run Prettier without `web/.prettierrc`, which means no semicolons, single quotes and 110 columns.
- `prettier` is pinned exactly.
- Locally, run `git config blame.ignoreRevsFile .git-blame-ignore-revs` once per clone.
- An ESLint disable carries its reason, as the two auto-correct effects' `react-hooks/set-state-in-effect` disables do.
- tsconfig has `erasableSyntaxOnly`, so no TypeScript parameter properties.
- In `web/Dockerfile`, keep `dev` the last stage.
- The web image sends the security headers in `web/security-headers.conf` on everything it serves itself, included in every `location` of `nginx.conf.template` that has an `add_header` (one there replaces the server's). Its content security policy names only `'self'`: never an inline `<script>` or `<style>`, a `style` attribute in markup (React's `style` prop goes through the DOM and is fine), or anything loaded from another host. The e2e fixture fails a spec on anything the policy refuses, and `check-image.sh` asserts the headers.
- `nginx.conf.template` proxies `/api/auth/sso/callback` in a location of its own, the same as `/api/` except that its access log line has no query (`log_format no_query`): the query is a sign-in's code and state. A header or setting added to `/api/` goes there too; `check-image.sh` asserts the query reaches the API and not the log.
- For the whole stack, run `docker compose up --build` from the repo root.
  - The SPA is at http://localhost:5180. Sign in as `admin@ferryman.dev` / `password123` or `member@ferryman.dev` / `member123`.
  - The demo source database is host `demo-db` (database, user and password `demo`/`postgres`/`demo`; schemas `src`/`dst`).

## Data and requests

- Every API call goes through `api/client.ts` under `/api`. API routes themselves stay unprefixed.
- `request()` sends `X-Requested-With`, flattens a 422 `detail`, and reports any 401 except login's through `onUnauthorized`.
- A fetch whose inputs can change while it is in flight is latest-wins (`lib/latest.ts:useLatestRequest`).
- Each of a page's requests has its own error slot (`lib/errorSlots.ts:useErrorSlots`). A request's failure is shown through `components/ErrorText` (an alert, scrolled into view), never a bare `<p className="error">`.
- A page keyed by a route param renders an inner component with `key={id}`.
- **Lists:**
  - A list is `null` until it loads.
  - Before its first answer a list shows `components/Skeleton`'s `SkeletonRows`, whose cells come from the table's own header (one a heading, in its `wide-col`/`opt-col`/`card-hide` tier), then the empty state only after an empty response, and neither after an error (`lib/listState.ts:listStatus`).
  - A paged list asked again (another page or filter) keeps its rows, at full contrast, sets `aria-busy` on the table and tells its `Pagination` it is `busy` ("Updating…") until that answer arrives, compared by what was asked (`answered !== asking`); a poll asks the same thing and marks nothing. Never blank or dim a list that has rows.
  - A filtered-to-nothing result offers to clear the filters.
  - Every list's empty or filtered-to-nothing row is `components/EmptyRow`.
  - A paged list's filters and paging live in the address (`lib/listParams.ts:useListParams`: `page`, `size`, and the page's own filter keys), never in state: Back returns to the filtered page, and the view can be bookmarked. A default is never written, a change replaces the history entry, and a filter change goes back to the first page in the same `set`.
- **Loading:** content that hasn't answered yet is a skeleton, never a line of "Loading…": `SkeletonRows` in a table, `SkeletonBlock` for a page (`PageState`), a pane, a tree's level or a chart. Each carries its words visually hidden. A control whose choices are being fetched says so in itself: `Select`'s `loading` text, with a spinner and a line running along its bottom edge, disabled until they arrive, and only while it has no value to show. A metric card (`components/MetricCell`) that hasn't answered is bars for its figure and note, with the same line along its bottom edge, after `--dur-wait`; one that failed is "—" and "not loaded", never a bar that waits. A pipeline's page loads in its own shape (`components/PipelineDetailSkeleton`, its chart cards included): when its card, header or charts change, change the skeleton with it. An edit page loads in its form's (`components/FormSkeleton` through `PageState`'s `loading`: the form's own classes, its fields as bars, the role form's permission groups): when a form's layout changes, change its skeleton's classes and counts with it.
- Follow a run in flight with `lib/usePolling.ts`. Poll only while something on screen is active; stages and `isActive` are in `lib/runs.ts`.
- **Sign-in page** (`auth/Login.tsx`): what it offers is the server's answer (`GET /auth/methods`), a password form alone until it arrives or if it fails. Single sign-on is a link to the API (`ssoStartUrl`, carrying this address as `next`), never a request. With passwords `limited` the link is the primary action and the form shows only to someone who asks for it. A sign-on that signed nobody in comes back with `sso_error`, whose words are `lib/sso.ts`'s, said once: the code is dropped from the address.
- The version shown at the foot of the sidebar is `/me`'s `version`, the API's own (`ferryman.VERSION`). Never build a version into the SPA or write one in it.
- Which pipelines use a connection is the server's `pipelines`: a list, or null when it wasn't looked up (no `pipelines:view`). Never read null as "none", and never work it out by listing pipelines.
- Whether a connection may be used is the server's `usable`. An unusable one stays listed, tagged Restricted, with nothing that would use it; the wizard shows it disabled with "No access".
- Where a pipeline reads, writes and runs next is the server's answer (`reads_from`, `writes_to`, `next_run`, `retry`). Display it; never re-derive it. So is a related object's name (`source_connection_name`, `destination_connection_name`, a run's `pipeline_name`): never looked up by listing another resource. A place is shown joined with its own `separator` (`lib/target.ts:placeText`: `sales.orders`, `lake/sales/orders`), never a literal `.`.
- A page fetches only what its route's permission implies; anything more is fetched, and shown, only after `can(...)`. A role valid under `IMPLIES` never sees a load error.
- A connector is named by the catalog's `display_name` (`lib/connectors.ts:connectorName`), never by the key a connection stores. Where a connection points is the server's `server` and `namespace`, never read from `config`; the namespace is headed in the connector's own word (`namespaceLabel`), the listed ones joined when they differ.
- **Contracts:**
  - The wizard's option matrix is `wizard/matrix.ts`, tested against `wizard/matrix.contract.json`.
  - Permissions are read through `auth/permissions.ts` (`canDo`, `useCan`), tested against `auth/permissions.contract.json`.
  - Regenerate both from the engine; never edit them by hand.
- **Permissions in the UI:**
  - Hide what the user can't do. The API is the boundary.
  - Every route names its permission (`RequirePermission`), and the menu comes from `navItemsFor`, grouped by `navSectionsFor`: Overview, then Data (Pipelines, Connections, Runs, Catalog), Monitoring (Data flow, Alerts, Audit log), Access (Users, Roles, API keys) and Settings (Organization). A section none of whose links the user may see is left out, heading and all.
  - Each section is a list named by its heading (`aria-labelledby`), and the heading is not a heading element, which would put four `h2`s before every page's `h1`. In the rail the heading becomes a divider, visually hidden, never removed.
  - A page that calls `useCan` needs `signInAs` in its test.
- Column existence is `Object.hasOwn(columns, name)`, never `in`.
- **Catalog** (`pages/Catalog.tsx`, a split pane): a tree of destination connections grouped by connector (`lib/destinationCatalog.ts:destinationGroups`), down to tables, which are leaves (a table's columns are in the pane only), each level read when it opens and kept, its failure shown on its own node; the pane shows the chosen level. A table's mark is `tableMark`: "No pipeline" only when the server says it looked pipelines up (`pipelines_shown`). An unusable connection is listed, Restricted, never read. The pane's Refresh reads the chosen level again; "Table name contains" narrows the tables already read, and under a cut listing asks the server for the names starting with what was typed (`listDestinationTables(…, prefix)`), added to the listing. Below 1024px the tree stacks above the pane, and choosing a table scrolls the pane into view. Both are list cards (and keep their surface on a phone): the tree's toolbar is the name filter and the switch (`.catalog-tools`), its rows hover and are chosen as menu links are; the pane's toolbar is the chosen level as a breadcrumb back up the tree (its last part the `h2`, a table's named whole, `schema.table`, focused when a level is chosen from the pane), Compact and Refresh, then the level's figures (`.figure-strip`), its table edge to edge under a `.list-label`, and a foot (a table's columns, and where its pipeline reads). Nulls are in words (Allowed, Not allowed).
- **Data flow** (`pages/DataFlow.tsx`, a lineage diagram in `components/LineageDiagram.tsx`): the server's rows per pipeline (`GET /flow`), laid out by `lib/dataFlow.ts`: connections first (`connectionLineage`), then one connection's tables and pipelines (`tableLineage`, `?connection=`). Fixed columns, a place read and written being a card on each side, never a loop; each column ordered beside what it joins (`ordered`). Cards are HTML (a connection a button, a pipeline's name a link, a table text), lines an `aria-hidden` SVG measured from the cards' layout and again on resize. The page is the metric cards (what the card shows, counted from the server's rows) over one list card: Window and View (Diagram or Table, `?view=table`) as `Segmented` and Refresh in its toolbar, a `.list-head` with the level as a breadcrumb (one `h2` for both levels, focused when the level changes) and the legend, one `.list-help` line, the diagram or the table edge to edge, and a `.list-foot` with the totals and where run history starts. The diagram's dot grid is on the card itself; its cards are outlined, each with its kind in a `.lineage-icon`, its status in words beside its dot and its figures at the end of a `.lineage-sub` line; a failing one is outlined in `--danger`. Lines start at a dot and end in an arrowhead (SVG markers per kind of line, ids from `useId`), a failing pipeline's dashed `--danger`. Below 640px the table replaces the diagram and View is not offered.

## Wizard and forms

- **The wizard is a form:** Next and Create pipeline are its submit buttons, and a submit moves on only when Next could (`blocker`). A field that acts on Enter itself (the folder picker, a new namespace's name) prevents it, so Enter there never moves the wizard on, and leaves an input method's keys alone (`lib/keys.ts:isComposing`): Enter there confirms a candidate.
- **Steps:** Route → Columns & key → Behavior → Schedule & review. The table's columns are shown once, on the key step (`KeyStep`), with the whole card's width; the edit form puts `KeyStep` under the behavior options.
- **Behavior step** (read strategy → write mode → delete):
  - It narrows downward only, and invalid options are hidden, not disabled; one line under each group says which and why.
  - Each set of options is a `fieldset` named by its `legend` (`option-group`).
  - A row cap that isn't one blocks Next (`onRowCapInvalid`): the cap in state is then an earlier value. The field clears that when it unmounts.
  - Write mode is not narrowed by the delete strategy; the delete strategy auto-corrects instead.
  - The auto-correct effects in `Wizard.tsx` and `PipelineEditForm.tsx` depend on `writeMode` and the destination connector.
- **Route changes:**
  - Choices tied to the route reset in the handlers (`selectSource`, `selectStream`, the namespace change), not in effects.
  - Neither end can be chosen until the connector catalog has loaded (`catalogReady`): what choosing one asks for is the catalog's answer.
  - The pipelines already writing a destination come from the control plane (`listTargets`), fetched apart from its namespaces, so a destination that can't be reached never hides them (`loadDestination`).
  - Next re-checks that the read strategy and the key and cursor columns still exist.
  - A source whose streams are folders (the catalog's `browsable_streams`) gets `components/FolderPicker` in place of the table list: a text field whose typed path is the stream as typed, and a list that asks for one level (`listStreamFolders`) only when it is opened, never `listStreams`. A folder a pipeline already reads is noted, not disabled: one folder can feed several pipelines by file name.
  - When both ends reach one database (equal `database_key`s, the server's answer: one connection that is both, or two to that database), the source table counts as taken (`isSourceTable`): the default target moves off it, and a typed one blocks Next. Never compare connections' settings yourself. Names are compared as the destination's database compares them, by the catalog's `names_ignore_case` (`sameName`).
- **State:**
  - Only what the user typed is state (`nameEdit`, `destNsEdit`, `destTableEdit`, `pkEdit`). Defaults are derived in render.
  - A disabled wizard button says why: `Wizard.tsx:blocker` is both the gate and the text.
- **Key and cursor:**
  - The source's own primary key is preselected and locked (`sourceKey`).
  - The cursor picker offers only the schema's `cursor_columns` when it lists them, and with one, that is the cursor, derived in render (`cursor`).
  - An empty `cursor_columns` means the table can't be read incrementally: `INCREMENTAL` isn't offered (`noIncremental` in `readReason`), and the edit form clears a saved cursor with a notice.
  - The schema answer's `cdc: false` means the table can't be read by CDC though its source can (a folder that isn't a Delta table): `CDC` isn't offered (`noCdc` in `readReason`). Never decide it from the file format yourself.
  - Each column has a Copy box beside its key box (`ColumnTable`, `lib/columns.ts`): only what the user unticked is state (`leftOutEdit`); the key and the cursor are copied whatever it holds. Nothing unticked sends no `read_config.columns` (every column, a later one too); otherwise the copied list. The edit form sends the saved list back untouched until a box changes, with a new key or cursor added, and offers a restart from the beginning when a column left out is copied again, only under `MERGE` and not for `FULL_LOAD`, and says under `APPEND` that the rows already copied stay without it; a restart refused after the save is said in a toast, the save kept. No Copy boxes in Blob Storage's payload mode.
  - The edit form locks the key only when the saved key equals the source's (`keyLocked`).
  - Without `connections:use` the edit form reads no columns (`canReadColumns`): the read strategy and the key stay as saved and the cursor offers only the saved one, said once in visible text; everything else can change, as the server lets it.
  - Until the table's schema has loaded, or if it fails to (`schemaKnown`), the edit form offers only the saved read strategy, as without `connections:use`. A saved strategy the schema rules out gets a notice saying why, and Save refuses it.
  - It deselects a saved key or cursor column the table no longer has, and blocks Save with a notice.
- **Wizard persistence:**
  - The wizard is `/pipelines/new?step=N`. Only an integer names a step.
  - Its draft lives in `sessionStorage` (`wizard/draft.ts`), type-checked on load, kept with its maker's user id and given back only to them, and cleared on create and Cancel.
  - Pre-flight runs again whenever what it would send changes, and an answer shows only for the request it answered (`preflightKey`).
  - The draft restores choices, never the table's columns: every step past Route is blocked, and pre-flight held, until they are read again (`schemaState`), and the key step says whether they are loading, failed to load or are none.
- **Forms:**
  - The primary action is a `type="submit"` button in a real `<form onSubmit noValidate>`; every other button inside is `type="button"`.
  - **Where a create form goes:** up to about four short fields, a `ConfirmDialog` with `asForm` (users, alert channels); anything larger, its own page at `/…/new` and `/…/:id`, headed by `Breadcrumb` (connections, pipelines, roles, API keys). Never a form revealed inside a list page.
  - A dialog that takes input keeps it, with the server's reason in `error`, when the request fails.
  - A permission you don't hold is a disabled box, explained once in visible text above the grid (`CANT_GRANT_NOTE`, linked by `aria-describedby`), never in a tip per box. The boxes of a role and of an API key are `components/PermissionGrid`, which says under the grid which other boxes a tick moved.
  - A connection edit asks the server first (`updateConnection(..., { dryRun: true })`) and, when the change restarts pipelines, confirms in a `ConfirmDialog` naming each one, what moves, and what it costs (a dropped slot, rows deleted under CDC with HARD_DELETE); only the confirmation saves, sending the body the dry run was asked about and the confirmed ids (`confirmed_restarts`; `[]` for a save that asked nothing), and nothing at all once the form is gone. A restart with `because: 'connection'` offers no Cancel. Which pipelines move is the server's answer, never the SPA's.
  - The connection form is rendered from the connector's `config_schema` (`title`, `examples`, `x-secret`, `x-group`, `x-pair`, `display_name`). Its presentation lives in the schema, not in the SPA.
  - A connection's `roles` is a list: `source`, `destination` or both. The form offers the roles the catalog has entries for, `both` rendered from its own `both` entry; the edit form can change the role.
  - A source with a `read_schema` (a folder's file settings) shows it on the Route step under the table (`ReadOptionFields`, rendered like the connection form, with `x-when` and `x-enum-titles`). Only what the user changed is state (`readOptionsEdit`); the rest is the schema answer's `read_options`. A change resets the key and cursor and reads the columns again, except to an `x-editable` one (how new files are found), which decides no columns. The edit form shows the saved settings, fixed, and offers the `x-editable` ones, sending only what changed. It asks for the columns with its `pipeline_id`, and the wizard says so on the key step when the answer is `sampled`.
  - A connector with `cloud_sign_in` offers **Sign in with**: its own secret (named by the title of the secret in `cloud_replaces`: Password, SAS token), or a credential from `/connections/cloud-credentials`. With a credential its `cloud_replaces` are hidden and never sent; without, those that aren't secrets are required. What each cloud needs is the catalog's `cloud_needs`.
- **No `title` attributes.** A button's short label is a `Tooltip`, a cut value `FullText`; anything a row has no room for (exact times, full ids, lists) goes in a details dialog or an expanded row, and a meaning in visible text.
- **Field help:** a field's help is `components/FieldHelp`, a line under its control, always shown, that the control references by `aria-describedby`. Never put it, or any hint, inside the label: its text becomes part of the field's name.
- **Field errors:** a field's own error sits directly under it (after its help); the control takes `aria-invalid` (outlined in `--danger`) and adds the error's id to its `aria-describedby`.
- **Choices:** two or three short choices are `components/Segmented` (radios under segments; `SEGMENTED_MAX`); more are a row of radios (`.radio-row`), and choices that each need a description are option cards. An on/off setting is a switch row (`.toggle-field`): its name, with its help under it (`.toggle-text`), at the start and the switch at the end.
- **Numbers and dates** are US English whatever the browser's language, as every word on screen is: `toLocaleString('en-US')`, `Intl.NumberFormat('en-US', …)`, and `'en-US'` for a date, which still shows in the viewer's own time zone and on the viewer's own clock: spread `lib/clock.ts:VIEWER_CLOCK` into every time's options, so a 24-hour reader gets "21:46", never "9:46 PM". Never the runtime's locale (`toLocaleString()`, `[]`, `undefined`), in code or in a test's expected value.
- **Enums in words:**
  - Run statuses and roles are shown in words (`statusLabel`, `ROLES`), and so are a connection's roles (Source, Destination), in one neutral tag.
  - The tenant is "organization" on screen (`/me`'s `tenant_name`); never show the word "tenant".
  - Read, write and delete strategies keep their enum names, with a tone per value (`lib/behaviorTags.ts`).

## Structure and accessibility

- **Headings:** every page has exactly one `h1`, its title or `Breadcrumb`. Card and dialog titles are `h2`, and so are a page's section titles (`h2.label`).
- Detail, edit and new pages head themselves with `components/Breadcrumb`, and related objects link to each other.
- A pipeline's page sorts its settings into three groups, each an `h2.label` over a `dl.kv` of label and value: Behavior, Columns, Schedule. A new setting joins the group it belongs to, never a fourth list. A value that can be long (a column's name) is a `.tag.fit`: it wraps within its group and shows whole, never cut behind a hover.
- A page whose sections need different permissions (Organization) takes the list in its route guard and nav `needs`, and opens for any of them; each section shows only to whoever holds its own.
- **Focus:**
  - The only focus indicator is the global `:focus-visible` outline, `--focus-ring` wide at `--focus-offset`. No per-component ring, no accent halo (`box-shadow`) on hover or an open control, and never `outline: none` on a control: only on an element code focuses and the user can't (`tabindex="-1"`), with a Stylelint exception comment saying so.
  - The shell starts with a skip link to `main#main`.
  - A change of route titles the page (`Layout`'s `pageTitle`: its menu section, then "Ferryman") and, when it came from the menu, focuses `main#main`. The focus waits for the link's own path to be the one shown, since the router renders it in a transition. Any change of path closes the drawer for good (state adjusted as the new path renders), and the title goes back to "Ferryman" when the shell unmounts.
- **Icon buttons:**
  - A repeated icon button names its object in its `aria-label` ("Delete orders"). Its short label is a `components/Tooltip` around it, shown on hover and keyboard focus. Never `title`. Why it can't be used is that Tooltip's `reason`, which makes the button `aria-disabled` and keeps it focusable, so the keyboard and touch reach the reason; never native `disabled` for a button with a reason, only for one that is busy.
  - Its hover color is an `act-*` class: run, resume and enable `--ok`; pause `--warn`; disable `--tag-magenta`; restart and test `--info`; edit `--tag-blue`; delete (`.danger`) `--danger`; anything else `--accent`.
  - The Tooltip bubble never takes pointer events (it covers part of the button above); it stays open on hover by position (`useBubble`).
  - Row deletes use `components/DeleteButton`.
  - Every row action is an icon button; an icon more than one screen uses lives in `components/ActionIcons.tsx`.
  - Icons are inline SVG at `--icon-sm`/`--icon-md`, stroke 1.5. Never a Unicode glyph. `--icon-lg` is only for an icon with text in it (`FileIcon`).
  - A connector's icon is `components/ConnectorIcon`: our own line glyph for the kind of system (`KINDS`: every relational database the same, every file store the same, every document database the same), decorative and left of the name (connections, connector cards, pipelines by `source_connector`). A new connector gets a `KINDS` entry; never a product's own icon or a vendor's logo.
  - The Ferryman mark is `components/BrandMark`, drawn from `docs/brand/` (recolored to the app): colored only by the `--brand-*` tokens, which are the theme's `--text`, `--accent` and `--text-2`, decorative beside the name, which is text in the app's font (sidebar and top bar at 20px). The sign-in card alone heads with the whole logo, mark and word (`BrandLogo`), across the card's width, inside an `h1` named by visually hidden text.
  - A pipeline reading files shows a page with its `file_format` in a band (`FileIcon`, via `SourceIcon`: CSV, JSON, JSONL, PQ), named for assistive tech since nothing else in the row says it; a Delta table shows the database glyph. Every pipeline row's icon sits in a `--icon-lg` `.icon-slot`, so names line up.
- **Dialogs:**
  - Use `ConfirmDialog`: it can't be dismissed while `busy`, ignores a drag that ends on the backdrop, and traps Tab. A dialog that only shows something (a key's details) takes `info`: one Close button.
  - A dialog that shows a secret once is `dismissible={false}` (`components/NewKeyDialog`).
  - A dialog stays open until its request succeeds; a refusal shows in its own `error` (`role="alert"`), never a toast.
  - An outcome of a control inside an open dialog (a key copied) is said beside it, as a `role="status"` line.
  - Toasts sit above every layer, the dialog backdrop, `Select` lists and tooltips included (`z-index` 300). Several are a stack (`components/Toaster`): the newest whole and in front, up to two before it showing an edge behind it, the rest out of sight; the button over the stack ("Show all N notifications") opens it into a column, newest on top, that scrolls under the button when it is taller than the window, and a stack down to one toast starts closed again. A toast behind keeps its role and its text (hidden by `opacity`, never `visibility` or `inert`): two raised together must both be announced. Only its Dismiss button is `inert`. While the focused Dismiss button belongs to a toast that is no longer the newest, the stack shows open: never put a focused control behind another. A success toast's timer waits while its Dismiss button has the focus, and starts again whole when the focus leaves: a toast never goes with the focus in it.
  - Escape on an open `Select` closes only its list; it never reaches the dialog behind it.
  - A list opened from a control (`Select`, `FolderPicker`) is placed and dismissed by `components/useAnchoredList`, never by a copy of it. Anything placed from another element's box (that list, a tooltip's bubble) takes `lib/settled.ts:useSettled` and measures again when it changes: an arrival that scales or moves its contents leaves a box measured mid-way a few pixels off.
  - An open `Select` closes on a page scroll only when its trigger moved: a click that scrolls the trigger into view fires its scroll event after the list opens.
  - `ConfirmDialog` renders itself at `document.body`, so it inherits nothing from where it is opened. Never add a second portal around one, and never style a dialog through an ancestor selector.
- **Tables (`table.grid`):**
  - Row height is the signed-in user's density (`lib/density`, `data-density` on the root, kept per user in the browser): comfortable 32/40px, compact 28/32px with 24px row buttons. A list's filter row ends with `components/DensityToggle`, one Compact button pressed for compact (`aria-pressed`); never a second control for it.
  - A list is one card, `div.list-card`: the filter row (`.table-filters`) along its top, the `.table-scroll`, and along its foot the `Pagination`, or for a list whole in the browser `components/ListFoot` (the count shown of the total, and a chosen order); the table gives its outline, corners and shadow to the card. A load error stays above the card. A card can have a head under its toolbar (`.list-head`: what it shows, a legend) and one help line (`.list-help`); the Data flow diagram sits in it as a table would. On a phone the card gives up its surface (rows are cards). Never `overflow: hidden` on it: it cuts an open `Select`'s list.
  - The filter row ends with one `.list-actions` group, which wraps whole onto its own line when the filters leave no room: `DensityToggle`, then `components/RefreshButton`, given the list's own load, which returns its request's promise (busy until it settles; a failure shows in the list's error slot), then the list's create button (`.btn` with `PlusIcon`: New pipeline, New role…). A list's create button is there, never in the page heading. A name filter is `components/NameFilter`: its visible word, and a search glass inside the box.
  - Every one sits in a `div.table-scroll` and has one `.grow` column. Never make the table `overflow: hidden`.
  - Long values go in a `.cap` span (or a `.grow` cell) inside `FullText` (`components/Tooltip`), which shows the whole value on hover only when it is cut. Never `title`, and never a tab stop for it. Past a 1440px table each cap widens by `--cap-grow` (`.table-scroll` is a size container), so wide screens share the space instead of giving it all to `.grow`.
  - Row actions go in a sticky `actions-cell`.
  - A row that opens something opens from anywhere on it (`tr.clickable`, its actions excepted), and its name is the link to the page or a `button.link` for a dialog; a row that opens nothing names it as text.
  - A row that opens to show more (runs, audit events) toggles from a `.row-toggle` button with `aria-expanded`/`aria-controls`, into a `td[colspan]` holding a `.row-detail` panel.
  - A column sorts its table through `components/SortHeader` (a button in the `th`, `aria-sort` on it), the order in the address (`sort`, `dir`); the third press puts the server's order back. Only for a list that is whole in the browser (pipelines): never sort one page of a paged list. Wherever one of those headings is hidden (a `wide-col` column below 1600px, the whole head on a phone's cards) the page shows a Sort list over the same state, naming every order of every sortable column.
  - Low-value columns get a tier: `wide-col` hides below 1600px, `opt-col` up to 1023px.
  - Up to 640px a list table is cards: every cell but the first, the actions and `card-hide` cells carries a `data-label` equal to its header (`test/cards.ts:expectCardLabels`). A column whose cells are `card-hide` has it on its heading too: the skeleton takes its cells from the headings. The primary-key picker (`col-table`) stays a table.
- **Drawer:** up to 1023px the sidebar is a drawer. `DRAWER_QUERY` in `Layout.tsx` and the CSS media query must agree; `src/breakpoints.test.ts` fails when a component's query (`DRAWER_QUERY`, `RAIL_QUERY`, `NARROW_QUERY`, `PHONE_QUERY`) is not one the stylesheet has. Breakpoints are range queries, `(width < 1024px)`, never a `max-width`/`min-width` pair a fractional width falls between.
- **Sidebar:** a panel of its own: rounded (`--radius-lg`), outlined, `--space-2` in from the window's left, top and bottom, at every width where it is not a drawer. The drawer is flush and square: it slides over the page from the window's edge. Its fill, edge and shadow are the `--sidebar-*` tokens, which lift it off the dark page and leave it the night on the light one. The `.sidebar-shell` around it holds its place and its edge handle (`.sidebar-handle`, in the night scope too).
- **Menu links:** a hovered link fills with `--surface-2`; the page's link is marked by the menu's one marker (`.nav-mark`, in the `nav`, placed on the `aria-current` link by `lib/useMarkSlide`): the `--highlight` fill and a 2px `--accent` bar at the sidebar's edge, under the accent icon and semibold name. Never a marker per link or an `.active` fill of its own.
- **Rail:** from 1024 to 1279px the sidebar is a 56px rail of icons, each link named by a `Tooltip` beside it (`side="right"`, `names`); its labels are visually hidden, never removed. From 1280px the handle on the sidebar's edge folds it into the same rail, kept per user (`lib/sidebar.ts`), sliding: its width is the class `narrow` at once, its layout `rail` only once a fold into it has slid (`railShown`), so the open layout is cut by the moving edge, and the rail's dividers take a heading's height so no link moves; its name is "Collapse sidebar", never "menu", which is the drawer button's. The rail is the class `rail` that `Layout` sets (never on the drawer), not a media query; `RAIL_QUERY` ends where the stylesheet's `(width < 1280px)` padding does.
- **Charts:** use Recharts, lazy-loaded, with `--chart-1…7`. Every chart has a text legend and a "View as table". Never color alone. A diagram of things and how they connect (Data flow) is HTML cards with SVG lines, not a chart, under the same legend and color rules; its table is the card's other View.
- Mockups render in the app's real fonts: load the `@fontsource/ibm-plex-*` stylesheets `main.tsx` imports (or build the app and use its CSS), use token values, and check with CDP `CSS.getPlatformFontsForNode`.

## Design system (`src/index.css`; why: `docs/decisions/design-system.md`)

- **Tokens:** every value comes from the token scales in the `:root` and `:root[data-theme='light']` blocks at the top of `index.css`. A literal is a bug, and Stylelint (`.stylelintrc.json`) fails on these:
  - a color literal (hex, named or a color function, `color()` and `light-dark()` included; `color-mix()` of tokens is fine) outside the token blocks;
  - any unit at all on padding, margin or gap (`grid-gap` too): a token, `0` or `auto` only;
  - the same on `font-size` or `line-height`, and on a radius, physical or logical, anything but a token or a percentage;
  - a `font-weight` or `font-family` that isn't a token, and the `font` shorthand except `font: inherit`;
  - an outline removed by any spelling: `none`, a zero width however it is written (`0`, `0rem`, `0.0px`) or `transparent`, in `outline`, `outline-style`, `outline-width` or `outline-color`.
- **Allowed literals:** border and outline widths (`1px`, `2px`), component dimensions and breakpoints.
- **Exceptions:** an exception needs a `stylelint-disable-next-line <rule> -- <reason>` comment saying why. Stylelint fails on one with no reason, and on one that no longer disables anything. `src/stylelint.test.ts` holds a case for each line above: add one with a rule.
- **Scales:**
  - spacing `--space-1…12` on a 4px grid;
  - type pairs `--fs-sm/--lh-sm` 12/16, `--fs-base` 14/20, `--fs-md` 16/24, `--fs-lg` 18/24, `--fs-xl` 22/28, `--fs-2xl` 28/32. A rule that sets a size sets its line-height;
  - weights `--fw-regular`, `--fw-medium` (controls, labels), `--fw-semibold` (titles). No 700;
  - control heights `--h-xs/sm/md/lg` 24/28/32/36; rows `--row-h` 32 and `--row-h-actions` 40;
  - radii `--radius-sm/md/lg/full`;
  - widths `--w-form` 460 and `--w-form-wide` 960. A page has no width cap. A settings form on its own page (`.form-page`: connection, cloud credential) fills the page in columns of at least 320px, at most three, and is one column on a phone; a radio row in it, or in the wizard's card, keeps `--w-form`, a field for a character or two (`input.short`) is as wide as what it holds, and the role boxes (`.access-roles`) flow into as many columns of at least 220px as fit;
  - `--gap-actions` 12 between every group of buttons.
- **Controls:** buttons, inputs and selects take a height token and center their content with inline-flex, never vertical padding. Icon buttons are outlined.
- **Buttons:** primary `.btn` (and a form's or the wizard's submit); secondary `.btn-secondary`, one rule with a form's and the wizard's other actions (`button.link`) and a dialog's Cancel, filled `--surface-2` and outlined `--border-container`; `.btn-ghost` is its 28px form (a pager, Copy). A busy button shows `components/BusyLabel`: the spinner beside what it is doing ("Saving…"). A toast's status is its icon (`Toaster`'s check or mark in a ring), never color alone.
- **Surfaces:**
  - in-page surfaces take `--shadow-sm` and overlays `--shadow-overlay`, both outlined in `--border-container`;
  - `--border` is for dividers and nested panels;
  - inputs and Select triggers are outlined in `--border-control` and filled with `--field-bg` (white on the light theme, never grey on a white card); a disabled text field drops its fill and takes `--border`, so it never looks editable.
  - a card is told from the page by its fill, not only its outline: `--surface` on `--bg` is at least 1.1:1 in both themes. The page is never white.
  - the sidebar and the top bar are the night in both themes: the `.sidebar, .topbar` rule sets every surface, text, accent, field, primary-button, status and tag-ink token to the `--night-*` values inside them. Style what sits in them with the ordinary tokens, never a per-theme rule; a new color token gets a night value there. What is portaled to `<body>` (a rail link's tooltip, a dialog) is outside the night and takes the page's theme.
  - no background patterns. The one drawing behind content is still water: the sign-in page's three waves and crest (`.login-waves`, `--wave-1…3`), and behind the app's pages two fainter waves and a fainter crest, fixed to the window's foot (`.app-waves` in `Layout`, `--wave-soft-1/2`, `--wave-soft-crest`). Text sits straight on the page over the app's, so every text token (`--accent`, `--ok`, `--warn` and `--danger` too, not only the greys) keeps 4.5:1 on both soft tones and on the crest, the darkest of the three on the light theme, where `--warn` has 4.50:1 on it and five more tokens are within 0.03. Measure a change to any of the three, or to a light-theme text token, against all of them. Hidden in print and forced colors.
- **Form labels:** `.form label` stacks a label above its control. A label that lays out its own contents (`.radio-block`, `.perm`, `.radio-inline` …) must be in that rule's `:not()` list, or its radio lands above its text.
- **Color roles:**
  - Lime (`--accent`) is signal only: focus, active nav, selection, brand, the PK tag, switches, every checkbox and radio (`accent-color`), and the hover of an icon button with no `act-*` class.
  - A highlighted row, option or chart band is `--highlight`, never `--surface-2` or `--accent-soft`.
  - Primary buttons are neutral (`--primary-bg`/`--primary-fg`).
- **Contrast:**
  - Text tokens keep at least 4.5:1 on `--bg`, `--surface`, `--surface-2` and `--highlight` in both themes, and the `--night-*` text on the night's surfaces; controls at least 3:1. Measure a new or changed token against all of them.
  - A fill that is a mix is measured too, composited over each surface it sits on: `--surface-3` (tooltips), a chosen option card's `--accent-soft` wash, a tag's wash. `--muted` fails on the first two in the dark theme: text there is `--text-2`. The accent tag's ink is `--accent-2`.
  - Each theme block sets `color-scheme`.
- **Fonts:** IBM Plex Sans for the interface and IBM Plex Mono for identifiers and figures. Only the numbers in a table are mono. They ship with the app (`@fontsource/ibm-plex-sans` and `-mono`, pinned exactly, imported in `main.tsx`: Sans 400/500/600, Mono 400/500), with their licenses in `public/licenses/`. The SPA loads nothing from another host: never a font, stylesheet or script by URL.
- **Forced colors and print** (the two blocks at the end of `index.css`):
  - A state shown by a fill alone (a switch, the active option, a chosen row or card) gets an outline or a system-color fill in the `forced-colors` block: add a new one there. `forced-color-adjust: none` only where the color is the data (a status dot) or the fill is a system color.
  - Print shows the page alone, in the light theme (`theme.ts:printInLight`), tables whole: every column, the `opt-col` and `wide-col` tiers included, fitted to the page. Look at a screenshot of a print change, not only its measurements. A control that does nothing on paper is hidden there, never one that holds data: a row's toggle carries the run's status or the event's time.
- **Motion:** four kinds are allowed, and nothing else moves. *In flight:* a running status's pulse, a busy button's spinner, a skeleton's pulse (the same `pulse`, `--dur-pulse`) and the line along a loading `Select` or metric card (`busy-line`). *Arriving:* a dialog fades in and settles (`dialog-in`), a toast rises into place (`toast-in`), a `Select` or folder list drops in (`list-in`), a tooltip and the drawer's backdrop fade in, a page fades in (`.page-enter`, keyed by the path in `Layout`), an opened row grows open (`.row-open` around its `.row-detail`). *Sliding:* the drawer, and the sidebar folding from its handle (its width, only from the handle, never on a resize or a reload). *Reordering:* a whole list's rows move to their new places when its order changes (a sort, a filter, a poll), and a row newly shown fades in (`lib/useRowSlide`, `--dur-enter`); the menu's marker moves to the new page's link (a transition on `.nav-mark`, placed by `lib/useMarkSlide`, `--dur-enter`), carrying on from where it is drawn when a page is chosen mid-slide, as a re-sort mid-slide does for rows; a sort heading's arrow turns in place. Arrivals take `--dur-enter`, lists and tooltips `--dur-fast`, and a slide `--dur-slide-in` opening (the drawer's backdrop in step) and `--dur-slide-out` closing; arrivals are keyframes with no fill, so nothing is left transformed, and nothing but a slide animates away. No staggered lists, counting numbers, sliding pages, shimmer or row wipe. A skeleton and a pager's "Updating…" appear only after `--dur-wait`. `prefers-reduced-motion` is honored by the one `reduce` block that stops every animation and transition: write a transition plainly, never inside a `no-preference` query; a script animation (`element.animate`) checks the query itself, which that block can't stop. Durations are `--dur-*` tokens.
