# Web: the design system

Moved verbatim from CLAUDE.md on 2026-10-24. This is the record of why things are the way they are: measurements, incidents, review findings (`review M-14`, `UX review UX-08`) and the history behind each rule. Sessions don't load it and it is not kept current: the rules are in `CLAUDE.md`, `engine/CLAUDE.md` and `web/CLAUDE.md`, and the code has the final word. Record a new decision as a dated section at the end of the file it belongs to, rather than rewriting an old one.

    **One design system, all tokens** (UX review UX-16; visual design review 2026-10-12). Everything in `index.css` comes from the
    scales at the top of `:root`; a literal is a bug:
    - spacing `--space-1…12` on a 4px grid (4·8·12·16·20·24·32·40·48);
    - type as size/line-height pairs: `--fs-sm`/`--lh-sm` 12/16 (labels, table headers, meta),
      `--fs-base` 14/20 (UI and table text), `--fs-md` 16/24 (section and card titles, brand),
      `--fs-lg` 18/24 (dialog titles), `--fs-xl` 22/28 (page titles), `--fs-2xl` 28/32 (metric figures);
      `--fs-xs` 11 exists for counters only and nothing renders it today. A rule that sets a size
      sets that step's line-height;
    - weights `--fw-regular` 400, `--fw-medium` 500 (controls, nav, labels), `--fw-semibold` 600
      (titles; `strong` too). No 700;
    - control heights `--h-xs/sm/md/lg` 24/28/32/36 and table rows `--row-h` 32 — `--row-h-actions`
      40 on any table with a `.row-actions` cell (Pipelines, Connections, Users), so 28px action
      buttons in neighbouring rows sit 12px apart instead of 4. Icon buttons are outlined (transparent
      fill): filled, they matched the header band. Every button,
      input and select takes a height token and centres its content with inline-flex — never
      vertical padding;
    - radii `--radius-sm/md/lg/full` 4/6/8/999;
    - layout: a page is at most `--w-page` 1440px wide (on a 1920px screen a run's pipeline and status sat 1000px
      apart); a form is `--w-form` 460px (single column) or `--w-form-wide` 960px (wizard, pipeline edit, role editor),
      where there were three widths; every group of buttons (form actions, row actions, pager, dialogs) is
      `--gap-actions` 12px apart, where they were 4, 8 or 16;
    - elevation: in-page surfaces (cards, tables, the metric strip) take `--shadow-sm`, overlays
      (dialog, popover, toast, tooltip) `--shadow-overlay`. Every such surface, and the login card, is
      outlined in `--border-container` (dark `#353a44`, 1.73:1 on `--bg`; light `#c4c4ba`, 1.68:1);
      `--border` (1.21:1) stays for dividers and the panels nested inside them. In the dark theme both
      shadows also carry a 5% white inset along the top edge. Before this a dark card was 1.08:1 on
      the page and its border 1.21:1, so it had no visible edge (the honeycomb, once behind it, made
      that worse). From the "glass" review (2026-10-24) only that edge was kept: translucency needs
      a busy backdrop and breaks the text-contrast checks, and a lime ring on every element made a
      focused field or a selected option look like all the others, since lime is signal only.
      Text inputs, textareas and Select triggers are outlined in `--border-control` (dark `#626874`,
      light `#8a8a80`: at least 3:1 on `--bg`, `--surface` and `--surface-2`, WCAG 1.4.11), and
      hover moves it to `--muted`. On `--border` an empty field measured 1.06–1.29:1 and could not
      be seen. Measured but left as they are: native checkboxes and radios (drawn by the browser,
      4.3–5:1), icon-button glyphs (8.5–9.6:1), and option cards and preset chips, which their
      radio or their text identifies; their selected state is lime and passes.
    Fonts are IBM Plex Sans (interface and headings) and IBM Plex Mono (identifiers, code), chosen
    on 2026-10-12 over Geist, Inter and Hanken + JetBrains Mono from live renders. Primary buttons are
    the neutral `--primary-bg`/`--primary-fg`; lime is signal only (focus, active nav, selection,
    brand, the PK tag, switches). Tables: a filled container with a tinted header band and the
    plain hover highlight (no animation: the wipe-in was removed as distracting, 2026-10-23); `th`/`td` shrink to content and the one `.grow` column takes the rest and truncates.
    Every table has a `.grow` column (run history, which had none, spread its columns evenly across the width),
    and any other value that can be long sits in a `.cap` span that ellipsizes it at `--col-cap` with the full
    value as its `title` (a block inside the cell: browsers ignore `max-width` on a cell). Uncapped, one
    63-character table name widened its column to 545px, squeezed the name to 160px and pushed Last run and
    the actions off-screen at 1280px.
    The surfaces, borders and hue-cycling login are the pre-2026-10-12 ones: the
    user kept that review's spacing, sizing, fonts and neutral primary buttons but not its other
    visual changes.
    Signed in, the page is a solid `--bg`; the honeycomb is a bloom in the sidebar's top-left corner, behind the brand (`.sidebar::before`, over an accent wash in `::after`; the sidebar is `isolation: isolate` so they paint above its background).
    It used to bloom from the content area's top-right with four patches across the page (2026-10-23); the login page keeps its own lattice.
    Sidebar links have no fill, which sat oddly on the honeycomb: hover only brightens the text, and the selected link is marked by a 2px accent bar at the sidebar's edge (like the warning bars' 2px), the accent icon and semibold text (`.nav-item.active`). Icons are inline SVG at
    `--icon-sm/md` with stroke 1.5 — never a Unicode glyph the fonts may not carry (ⓘ and ▸ rendered
    in Hiragino and Menlo).

## Stylelint enforces the token rule (2026-10-24)

"A literal is a bug" was a prose rule, and literals kept coming back.
`web/.stylelintrc.json`, run by `npm run lint` and so by CI, now fails on:
- a colour literal (hex, named or a colour function) outside the two token blocks, which are fenced with a disable/enable pair;
- a length on padding, margin, gap, `font-size`, `line-height` or `border-radius`;
- a `font-weight` or `font-family` that isn't a token.

Border and outline widths, component dimensions and breakpoints stay literal: they have no scale, and forcing one would only rename the numbers.

When this landed, the only hits outside the token blocks were:
- the two honeycomb masks (`#000` in a mask, which reads only alpha);
- the toast dot's 6px centring offset;
- the 1px divider gap of the phone metric strip.

Each now carries a disable comment with its reason. No visual change was needed.
Inline `style={{…}}` in TSX isn't checked. Three exist (the Select popover's position, two chart legend swatches); all are computed values.

## No page width cap; capped columns widen (2026-10-25)

The 1440px `--w-page` cap left a gap down the right of a 1920px screen, which read as a layout bug. Measured at 1920 and 2560 before removing it:

| Screen | Table, capped | Table, full width | Runs: pipeline column |
|---|---|---|---|
| 1920px | 1440px | 1632px | 835px → 1027px |
| 2560px | 1440px | 2272px | 835px → 1667px |

At 1920 the cap held back only 192px; the pipeline column was already 835px wide under it. The cap and `--w-page` are gone, by the user's decision; on a very wide monitor a run's name and status sit far apart again, and the row hover is what ties them.

Columns are flexible past 1440px through the caps, not the table layout. Each `.cap` widens by `--cap-grow`, a quarter of the table's width beyond 1440px (`.table-scroll` is an inline-size container, so `cqi` is the table's width). The Pipelines route column went from 275px to 370px at 1920 and 541px at 2560, showing table names that were cut off. Letting every cell size itself (`width: auto` past 1440px) was measured and rejected: the browser spreads the spare width by content length, so the `.grow` name column shrank to 223px and truncated names while Started took 446px.

## Connector icons are our own glyphs (2026-10-27)

- **Asked for:** a product icon left of each connection's name, on each connector card in the new-connection picker, and left of each pipeline's name for its source.
- **Not the vendors' logos.** Microsoft's terms for the Azure architecture icons permit them "in architectural diagrams, training materials, or documentation" only, and say not to use them to represent your own product (learn.microsoft.com/azure/architecture/icons, read 2026-10-27). A product UI is neither. The user chose drawn glyphs over shipping them anyway or monogram badges.
- **The glyphs** (`components/ConnectorIcon`) follow the icon rule: inline SVG on a 24 grid, stroke 1.5, `currentColor` in `--text-2`, `--icon-md`. Checked rendered at 16 px in both themes.
- **One glyph per kind of system, not per product** (the user's call, after a first cut gave Azure SQL a database in a cloud): a database for every relational database (PostgreSQL, Azure SQL), files in a container for every file store (Blob Storage), a plug for a connector the SPA doesn't know. Where a product runs is not what the icon says. The kind is the SPA's `KINDS` map, so a new connector needs an entry there.
- **Decorative** (`aria-hidden`): the name and the connector key are always beside the icon, so it adds nothing to a name read aloud.
- **The pipelines list takes its source's connector from the server** (`PipelineOut.source_connector`, and `destination_connector` beside it), worked out with `reads_from` in `api/pipelines.py:_places`. Looking connections up in the SPA would re-derive what the server knows, cost a second request, and leave someone who may read pipelines but not connections without icons.
- **File-based pipelines show their file format** (asked for the same day): on the pipelines list, a pipeline reading files from Blob Storage shows a page with its `read_config.options.file_format` reversed out of a band across it (`FileIcon`, chosen by `SourceIcon`).
  - **Measured at three sizes before building:** at 16 px (`--icon-md`) no label could be read; at 20 px three letters just could; at 24 px three and four letters read and five barely. The user chose 24 px with the band, so `--icon-lg` (24 px) is new, for icons with text in them only. Every pipeline row's icon sits in a 24 px `.icon-slot`, so a 16 px database glyph and a 24 px page leave the names aligned.
  - **Labels:** CSV, JSON, JSONL (the longest, readable only at 24 px) and PQ for Parquet. The user asked for TXT too; the connector reads no such format. A Delta table is a table, not files, so it keeps the database glyph. A folder pipeline made before formats were a pipeline's setting has none saved, and shows the storage glyph.
  - **Named, unlike the connector icons** (`role="img"`, "CSV files"): the format appears nowhere else in the row.
  - **The label is Plex Mono Medium** (`--fw-medium`): the app loads Plex Mono at 400 and 500 only, so semibold fell back to Medium anyway (checked with CDP `CSS.getPlatformFontsForNode`). It is `--surface` on a `--text-2` band, the same pair as body text in both themes.


## One lime highlight for rows, options and chart bands (2026-10-28)

- **Asked for:** a table row under the pointer was the gray `--surface-2`, while the Select list's active option was lime (`--accent-soft`). The user asked for the row to match the option, and for any other highlight that differed to match too.
- **Where highlights were:** the table row hover (and its sticky actions cell's fade), the Select's active option, and the hover band behind a bar in the run-timing chart (Recharts' `cursor`, `--surface-2`). Selected states (`.option-card.on`, `.preset.on`, the switch) were already lime and are a different state, so they keep `--accent-soft` and its accent border. Button hovers (ghost, icon) are a control's own feedback, not a highlight, and stay neutral.
- **Not `--accent-soft` itself.** Measured on `--accent-soft` over `--surface`, a hovered row's text failed AA: dark `--muted` 3.95:1, light `--ok` and `--warn` 4.41:1, `--danger` 4.48:1. The Select already had the problem: on `--accent-soft` over its `--surface-2` list, dark `--muted` was 3.68:1.
- **`--highlight`** is one opaque lime, `color-mix` of `--accent` into `--surface`: 7% dark (`#1e251c`), 8% light (`#f1f4ec`), the strongest that keeps every text token at 4.5:1 (dark `--muted` 4.52:1, light `--ok`/`--warn` 4.52:1). Opaque, it is the same color on the Select's `--surface-2` list as on a `--surface` table, and a sticky actions cell's fade matches its row without layering. The user chose it over the exact `--accent-soft`, which reads stronger but fails.
- **Not fixed here:** the accent tag (`.tag.accent`: the PK tag, a source connection's role tag) is `--accent` on translucent `--accent-soft`, so on any hovered row in the light theme it measures 4.12:1. It did on the old gray hover too.
- The timing bars on the band measure as they did on `--surface-2` (light orange and aqua 2.88:1 and 2.76:1 on both, under the 3:1 the series meet on `--surface`).

## Drift from the design system, fixed (2026-11-04)

Issue #143, from the 2026-10-28 full-stack review.

- **No "+" on create buttons.** Every create button read "+ New …", a Unicode glyph used as an icon, against "Never a Unicode glyph". They are text now ("New pipeline"), as Overview's already was; an SVG plus would have been a second icon for what the words say. "+ New key" became "New API key", the name of the page it opens.
- **A pending alert delivery doesn't pulse.** It used `pill running`, the in-flight dot. A delivery waiting an hour in backoff isn't in flight, so it is `pill waiting`: the same info color, still.
- **A turned-off alert channel has a Status column** (`pill ok` On, `pill canceled` Off), as pipelines and keys show theirs, where it was a muted " · off" after the name.
- **Amber and red keep their meanings across objects,** decided rather than changed. Amber is Config error (a run), Paused (a pipeline) and Expiring soon (a key); red is Failed, Disabled and Expired. Each dot sits beside its word, so color is never the only signal, and the pairing holds: amber means needs attention, red means stopped.
- **The narrower content padding covers the whole rail, up to 1279px,** where its query was `max-width: 1024px`, which disagreed with both `DRAWER_QUERY` (1023) and `RAIL_QUERY` (1024 to 1279). The issue called it off by one, but moving it to 1023px broke the rail's measured fit: at 1024px the pipelines table overflowed its frame by 11px, which `e2e/rail.spec.ts` caught. The rail decision's 920px frame at 1024 had counted on the narrower padding. So the padding now follows the rail's breakpoint instead: 24px at the sides from the drawer to 1279px, 32px from 1280 with the full sidebar. Between 1025 and 1279px the sides are 8px narrower than before.
- **Reduced motion stops transitions too:** the `prefers-reduced-motion` block set `animation: none` only, so the drawer still slid, the Select chevron turned and colors faded.

## The Ferryman logo, recolored to the app (2026-11-10)

- **Asked for:** the new Ferryman logo (`ferryman-vector.zip`: one SVG, the mark and the wordmark side by side, navy `#0a203a`, a purple arc `#7139ff` and blue water `#0799f5`) in the product, adjusted to the app's colors and brand. It replaced an earlier brand kit (a seal and lantern), which was recolored and placed but never merged.
- **What the file is:** a pixel trace of a 1536×512 image, not drawn vector art: every coordinate is a whole pixel stepping one at a time. It is three filled paths; the figure, the boat and the wordmark are one of them. The mark was split from the wordmark by where each subpath lies (the mark ends at x 476, the word starts at 512) into a square box. The original is kept as delivered (`docs/brand/ferryman-vector-original.svg`); a source drawn as vector, from the designer, would serve large prints better.
- **The colors**, chosen by the owner from three mapped onto the app's tokens: the figure, boat and word in `--text`, the arc in `--accent` (lime) and the water in `--text-2` (muted). It keeps the original's one dark color and two accents, with lime in one place: the design system keeps lime for signal (focus, the active link, selection) and the brand. Lime on both arc and water was louder and merged the two; a grey arc dimmed the strongest shape. The original's navy disappeared on the dark theme (on `#0a0b0d`); the theme's own text color can't.
- **Where:** the SPA draws the mark inline (`components/BrandMark`), colored by `--brand-ink`, `--brand-arc` and `--brand-water`, which are set from the theme's tokens, so it follows the theme with nothing per theme of its own: 20px before the name in the sidebar and top bar (it replaces the lime square and stands alone in the rail), 48px on the sign-in card. The name stays text in IBM Plex Sans, not the lockup's wordmark, so one typeface is on screen. At 20px the figure, the arc and the water still read, checked at full resolution on the dark sidebar's hex pattern. The favicons (SPA and guide) are the mark in the light colors, the dark ones in a dark browser (`prefers-color-scheme` inside the SVG); the guide's nav logo is the mark in either theme's colors; the README heads with the lockup, dark or light per GitHub's theme. `docs/brand/` lists the copies, which the SPA and the guide build from their own folders.
- **The sign-in card is the exception (asked for the same day):** the owner wanted the logo and name centered and across the card's width (272px inside it). In the app's type the name tops out at `--fs-2xl`, 28px, about 185px with the mark, and a larger size would be a step off the type scale; so the card heads with the whole logo, the word in the logo's own lettering (`BrandLogo`), not IBM Plex. A logo standing on its own is a drawing, not interface text; the sidebar and top bar keep the name as text. The `h1` holds it, named by visually hidden text, so the page keeps its one heading. The tagline stays left-aligned with the form, and now reads "Ferry data between systems, on a schedule you trust.", the verb taken from the name.
- **Not taken:** PNG or ICO icons and a web app manifest (the SPA serves only an SVG favicon).
- **Not checked here:** the guide's screenshots (`docs/site/screenshots/`) still show the earlier brand until they are retaken from a running stack (`npm run screenshots`); this session had no Docker. The README's `<picture>` was not seen on GitHub.

## Layered surfaces, a night sidebar and no honeycomb (2026-11-10)

- **Asked for:** a UI review. The owner found the light theme very bright, white and flat, the dark theme flat in the same way, and offered to drop the honeycomb, which no longer fit the Ferryman name.
- **Measured on the running app** (the stack run in the session, both themes, every page): the page, the sidebar and the cards were one color. Light: `--surface` on `--bg` 1.05:1, the sidebar the card's own white. Dark: 1.08:1. Only a 1px outline told a card from the page. Light inputs were filled `--surface-2` on a white card (1.11:1) and read as disabled. The light palette was warm off-white, where the lime becomes an olive and carries no identity.
- **Surfaces in steps.** Light: a cool grey page (`#eef1f5`) under white cards, 1.13:1, with a two-part shadow. Dark: slate-navy (`#0b0f14` page, `#151b23` card, 1.11:1), the near-black's neutral tint replaced by the water's blue. Inputs take `--field-bg`: white on light, the second surface on dark.
- **The night sidebar.** The sidebar and the top bar are dark in both themes (`--night-*`, `#090d12`), the owner's choice over a light sidebar on the light theme: it anchors the layout (17:1 against the light page) and the mark's lime arc is the same lime in both themes. One rule, `.sidebar, .topbar`, sets the surface, text and accent tokens inside them, so links, icon buttons and tooltips there follow without rules of their own; the brand tokens are set again because a token holding `var()` is worked out where it is declared.
- **The honeycomb is gone:** the sidebar's corner bloom, and the sign-in page's lattice with its hue-cycling zones (decorative motion, and orange through blue, neither the lime nor the name). In its place on the sign-in page, three still waves across the foot of the page, the logo's water, in `--wave-1…3` with the nearest crest in `--accent-line`. An inline SVG stretched to the width, hidden from assistive tech.
- **Contrast, measured for every pair** (text tokens on `--bg`, `--surface`, `--surface-2` and `--highlight`, both themes; the night's text on its surfaces): all at least 4.5:1, the lowest `--muted` on the dark highlight at 4.64:1. The grey light page put `--ok`, `--warn` and `--danger` at 4.43 to 4.49:1, so they are a step darker (`#137a3a`, `#ab4f09`, `#cf2020`: 4.78:1 or more on the page). `--border-control` is at least 3:1 on every surface. Chart series stay at least 3:1 on `--surface`.
- **Checked** in Chromium on the running stack: every page in both themes at 1440px; the rail, the top bar and the drawer on the light theme at 1100, 800 and 390px. The guide's screenshots were retaken from a fresh stack here (the script passed, the failed run included), with the session's Chromium, not the pinned Playwright's build, so a retake elsewhere may differ by a pixel.

## Text on three mixed fills reaches 4.5:1 (2026-11-12)

- **Found in** the second review pass (#317), computed from the token values (WCAG relative luminance, alpha fills composited over their backdrop); nothing rendered. Recomputed here with the same result. The rule's matrix was clean; these are text colors on fills it didn't list, because each is a mix.
- **A chosen option card's description, dark theme:** `--muted` on the `--accent-soft` wash was 3.69:1 in the wizard and 4.04:1 in the connector picker. It is `--text-2`: 5.45:1 and 5.96:1.
- **The chart tooltip's time, dark theme:** `--muted` on `--surface-3` was 4.36:1. `--text-2` is 6.45:1 (8.07:1 in the light theme).
- **`.tag.accent`, light theme,** the one an earlier entry left "not fixed": `--accent` on its wash was 4.23:1 over `--surface-2`, 4.13:1 on a highlighted row and 4.05:1 over `--bg`. Its ink is `--accent-2`: 5.75, 5.62 and 5.51:1, and 5.19:1 over `--surface-3`; about 10:1 in the dark theme. The comment on `--accent` that claimed it passed on the tag fill is corrected.
- **The rule** in `web/CLAUDE.md` now names mixed fills as surfaces to measure.

## The fonts ship with the app (2026-11-14)

- **Found in** the second review pass (#316). `index.html` loaded IBM Plex Sans and Mono from Google Fonts with a render-blocking stylesheet: every user's browser told Google its address and that it uses this console, and on a network with no outbound access, where Ferryman is often deployed, first paint waited on that request and the app then drew in fallback fonts, its table figures no longer mono.
- **Now** the fonts are the `@fontsource/ibm-plex-sans` and `@fontsource/ibm-plex-mono` packages, pinned exactly and imported in `main.tsx`: the five weights the scales use (Sans 400, 500, 600; Mono 400, 500), no italics. Vite fingerprints the files into `/assets/`, which the web image already caches for a year. The three links are gone, and the SPA asks no other host for anything, which is what lets #302's content security policy name only the app itself.
- **Every script the family has** is built, not Latin alone: a table or column name can be Greek or Cyrillic. Each `@font-face` carries a `unicode-range`, so a browser fetches a file only when a page shows a character from it.
- **Both formats** are built (`woff2` and `woff`), as the packages' stylesheets name them. Only `woff2` is ever fetched by a browser that can run the app; dropping `woff` would mean writing the `@font-face` rules ourselves.
- **The license** (SIL Open Font License 1.1) asks to travel with the fonts: each family's is served at `/licenses/`, and a test fails if a package upgrade changes its copy.
- **Measured** in Chromium against the built app: the only host asked is the app's own; the sign-in page fetches four files (Sans 400, 500, 600 and Mono 400, Latin), about 24 kB each, and `document.fonts` reports them loaded.

## Stylelint enforces what the rule says (2026-11-14)

- **Found in** the second review pass (#321), by probing the config with a scratch file. The stylesheet passed, but the config let through what `web/CLAUDE.md` says it fails: the `font` shorthand (`font: 700 13px/1.2 Arial` sets four values, none a token), an outline removed as `outline: 0 none`, `outline-width: 0` or `outline-color: transparent`, a disable comment with no reason, the `color()` and `light-dark()` functions, `ch`, `vw` and `%` on spacing, `grid-gap` and the logical radii.
- **Now** each is refused. The `font` shorthand is allowed only as `font: inherit`, the reset five controls use. `reportDescriptionlessDisables` and `reportNeedlessDisables` are on, so an exception says why and goes when it is no longer one.
- **Percentages and viewport or character units on spacing are refused too.** Spacing is the 4px scale; a share of a width is a layout decision and takes a disable comment saying so. One declaration needed it: the Data flow diagram's 25% column gap.
- **Component dimensions stay free:** `width`, `min-height` and the like take any unit, as the rule's "allowed literals" says.
- **A test holds it** (`src/stylelint.test.ts`): one case per line of the rule, run through Stylelint with the repository's config, and a few that must pass. The issue's probes are its first cases.

## Stylesheet cleanup (2026-11-14)

- **Found in** the second review pass (#323), by cross-referencing the stylesheet's class selectors against the markup.
- **Removed, nothing used them:** the rules `.option-card.disabled`, `.option-card .why` and `.test-result`; `:not(.opt):not(.chip)` in the form-label rule, naming classes that exist nowhere; the classes `menu-toggle`, `access-field`, `sign-in-field` and `pipeline` (on a lineage card), which had no rule and no test using them; `overflow: hidden` on `table.grid`, which the rule forbids and which did nothing; `.btn-danger:focus-visible`'s own ring color, against the one focus indicator.
- **Kept, though the issue lists it:** `--accent-2`. It is the accent tag's ink since the contrast pass, not unused.
- **The night scope** left `--field-bg`, the `--primary-*` tokens and the status and tag inks at the page theme's values. A token holding `var()` is worked out on `:root`, so on the light theme a field in the sidebar would have been white on a near-white outline (1.10:1), a primary button dark on dark (1.08:1), and `--danger`, `--warn`, `--ok` and `--info` 3.3 to 3.6:1. Nothing there uses them yet. The scope now sets them all, the inks to new `--night-*` tokens equal to the dark theme's: at least 7:1 on `--night-bg`.
- **A correction to the entry of 2026-11-10:** it says tooltips in the sidebar follow the night scope. A rail link's tooltip is portaled to `<body>`, so it takes the page's theme, as every tooltip does. That is left as it is; the rule in `web/CLAUDE.md` now says so.
- **A size with its line-height:** sixteen rules set a `font-size` and inherited the line-height. Each now sets its pair. Measured in Chromium before and after on six pages: two things move, both in the sidebar. The brand row is 4px taller (16px text on its 24px line, where it inherited 20px) and the email line 4px shorter (12/16), so the menu starts 4px lower and the footer is 4px shorter. The other elements measured are unchanged; `.toast`, `.option-card .t`, `.radio-inline` and `.login-tag` were not on the pages measured and inherit the same 20px they now set.
- **Comments with stale figures:** `--border-container` is 1.86:1 on `--bg` and 1.68:1 on `--surface` (it said about 1.7), `--border` 1.31:1 (1.21); `--muted` on the dark highlight 4.63:1 (4.52) and on the 12% wash 4.04:1 (3.95). The comment on `td.when` said the UI face while the rule sets mono; the comment follows the rule. The issue names a third stale figure near the light theme's `--accent`; its figures recompute as written (4.80:1 on `--surface-2`, 4.56:1 on the tag wash over `--surface`), so it is unchanged.
- **Literals:** the pulse and the spinner take `--dur-pulse` and `--dur-spin`. The 460px the issue names is already `--w-form`. The 24px width of the route arrow stays: a component dimension, which the rule allows.
- **One reduced-motion pattern:** the tree chevron's transition sat in a `no-preference` query while everything else relies on the `reduce` block that stops all motion. It is written plainly now.
- **`theme-color`** was the old near-black `#0a0b0d`; it is `--night-bg`, the top bar, and a test keeps the two equal.
- **The breakpoints test** the issue asks for: `src/breakpoints.test.ts` reads the stylesheet and fails when `DRAWER_QUERY`, `RAIL_QUERY`, `NARROW_QUERY` or `PHONE_QUERY` is not one of its media queries. The component tests mock `matchMedia` and could not see a mismatch.

## Forced colors and print (2026-11-14)

- **Found in** the second review pass (#319): the stylesheet had no `forced-colors` query and no print styles.
- **Forced colors.** In Windows high contrast the browser replaces every color and drops backgrounds, so a state shown by a fill alone was gone. Now, in `@media (forced-colors: active)`: a switch that is on is filled with `Highlight` with a `HighlightText` knob, and off is an outlined track with a `ButtonText` knob; the active option of a `Select` or the folder picker, the chosen row of the Catalog tree, a chosen card in the Data flow diagram, a chosen option card and the table row under the pointer take a 2px `Highlight` outline. A status dot keeps its own color (`forced-color-adjust: none`): the color is the data, and the status is in words beside it.
- **Left as the browser makes them:** the tone-colored edge of a pipeline's card (its status is in words on the card), tags, and the charts, whose SVG keeps its colors by the browser's own rule. How the chart series read against a system background was not measured.
- **Print.** A page printed its dark sidebar and top bar and the visible part of each scrolling table. Now `@media print` hides the menu, the top bar, toasts, filters, pagers, page actions, row actions and row toggles, and lets the page and every `.table-scroll` grow to their content. The theme is switched to light for the print and back after (`theme.ts:printInLight`, on `beforeprint` and `afterprint`): a browser prints no backgrounds by default, so the dark theme's light text came out on white. Doing it in CSS would have meant a second copy of every light token.
- **Measured** in Chromium with `forced-colors` emulated: the switch on and off as above, the active option outlined and the others not, and the dots in color. With `print` emulated: the sidebar, top bar, filters and row toggles are `display: none` and the table frame's overflow is visible; printing to PDF from the dark theme, the page was light during `beforeprint` and dark again after.
- **Not checked:** Windows itself with a real high-contrast theme, Firefox or Safari, and a printed page's look beyond those properties.

## Review of #362 (Copilot): units by allow-list, every spelling of zero, and print keeps the row toggles (2026-11-14)

- **The unit lists missed units.** The rule named the units it refused on spacing, type size and radii, and `dvh`, `svh`, `vi`, `cqi` and the like were not among them, so `padding: 2dvh` passed. A list of refused units always misses the next one: the rule is now an allow-list (`declaration-property-unit-allowed-list`), empty for spacing and type size and `%` alone for a radius. Nothing in the stylesheet changed to pass it.
- **A zero outline by another spelling** (`outline-width: 0rem`, `outline: 0.0px solid …`) passed, since only `0` and `0px` were matched. Any numeric zero with any unit is refused now; `0.5px` and `10px` are not.
- **Print hid data.** The print block hid `.row-toggle` as a control that does nothing on paper, but a run's status and an audit event's time are inside that button, so a printed run list lost its statuses. It stays. The entry above says the row toggles are hidden and that this was measured: it measured that they were hidden, which was the fault.

## Review of #362 (Copilot), second pass: a printed table keeps its columns (2026-11-14)

- **Print dropped columns.** A printed page is about 720px wide, so the width queries that drop `opt-col` below 1024px and `wide-col` below 1600px applied on paper: a run lost its duration, a pipeline its route and schedule. Letting the scroll frame grow did not bring them back.
- **Now** the print block shows both tiers again, and makes the table fit the page they no longer fit: the small type pair, cells at their natural width instead of the screen's shrink-to-content, and capped values that wrap, since paper has no hover to show the rest. Scoping every width query to `screen`, the review's suggestion, would have changed the queries `DRAWER_QUERY` and the others must match; restoring the columns in the one print block leaves them alone.
- **A first attempt was wrong** and only a screenshot showed it: wrapping anywhere inside cells still set to shrink collapsed each column to one character. Measuring the table's width alone had passed.
- **Transitions in print.** The same screenshot showed colors caught between the dark theme and the light one that `printInLight` switches to. The print block now stops transitions and animations, so the light theme is whole when the print is taken.
- **Measured** in Chromium with print emulated at 718px: the Runs table shows all seven columns and the Pipelines table all six, each exactly the page's width, and read correctly in a screenshot. Not printed on paper, and not at a phone's width, where the card layout would still apply.

## Print hides a page's header actions (2026-11-14)

- **Found in** Copilot's fourth review of #362, read after it merged. The print block hid `.page-head .actions`, a class no page uses: a list page's "New pipeline" is a link directly in the head, and a detail page's actions sit in `.row-actions`. They printed.
- **Now** print hides everything in a page's head but its title (`.titles`, or a bare `Breadcrumb`).
- **Measured** in Chromium with print emulated, on four pages: the buttons shown on screen are gone and the title stays; a breadcrumb's link back stays with it.

## Loading may move (2026-11-14)

- **The rule was "no decorative motion", and the first skeletons were still** (#379), on my recommendation. The maintainer, on seeing them: static and flat, they read as frozen; and the loading select's words needed motion beside them. Its spinner did turn, but at 16px in `--muted` it did not register.
- **Chosen by the maintainer** from live examples of each option, drawn in the app's tokens: a pulse for skeletons (over still, a shimmer and a wave down the rows) and a line running along the bottom of a loading select, with the spinner kept (over a larger accent spinner, moving dots and a shimmering field).
- **The rule now names what may move:** motion that says something is in flight, of which there are four (a running status's pulse, a busy button's spinner, a skeleton's pulse, a loading select's line). Decoration still may not: no shimmer, no row wipe. A fifth needs a decision.
- **The skeleton's pulse is the status dot's:** the same keyframes and `--dur-pulse`, starting when the wait (`--dur-wait`) ends, so the two never disagree about what "working" looks like. A shimmer would have been the one sweeping light in the app, on every row of a table at once.
- **The select's line** is `--accent`, 2px, along the bottom edge, and rests out of sight: with reduced motion (which stops every animation) there is no line at all, where a stopped one would sit under the first 40% of the field for no reason. The words and `aria-busy` remain.
- **Checked here:** in Chromium, a skeleton's computed animations are `wait-in, pulse` and the select's line `select-busy`; screenshots of both. Not checked: reduced motion on a real device, and forced colors.

## What appears eases in (2026-11-15)

- **Asked for by the maintainer:** clean animations and transitions, after seeing another product's dashboard. Its glass surfaces were considered and dropped: translucent cards need a busy backdrop to show at all, and text contrast can't be held over one. Before this the app animated a toast's arrival, hover colors and the drawer's slide; dialogs, lists, pages and opened rows appeared at once.
- **Chosen from live examples** of each option at three speeds: a dialog that fades in and settles (over a plain fade and a rise), a list that fades in and drops from its control (over an unfold), a page that fades (over one that also rises), a row that eases open (over a fade in place), a drawer that slides, at 180 ms (over 120 and 280).
- **Every one is an arrival.** Each is a keyframe animation on the element as it mounts, with no fill: once it has arrived, no opacity or transform is left on it, so nothing that measures or positions later sees a moved box. Nothing animates away. An exit would mean keeping a dialog or a page mounted after it is dismissed, in a codebase where "it is gone" is what the focus handling and the tests rely on; leaving at once also keeps every close as fast as it was.
- **The page fades in; it is not a cross-fade.** `Layout` keys a wrapper by the path, so the page that arrives fades in over 180 ms and the one that left is simply gone. A true cross-fade needs both pages alive at once (the browser's view transitions, asked for on every link). At this length the two are hard to tell apart; said here because the example showed a cross-fade. A change of search parameters (a filter, a wizard step, a page of a list) is the same page and does not fade.
- **A list drops, a tooltip only fades.** A tooltip is placed from its own measured box, on any side of its button; a transform while it is measured would put it a few pixels off. Lists and tooltips take `--dur-fast` (100 ms): they open many times a session.
- **A row eases open** through a grid row that grows from nothing (`.row-open` around the `.row-detail`), so the rows below move down with it. The panel is clipped while it grows, and stays clipped: its padding is wider than the focus ring of anything inside it.
- **The drawer already slid;** its backdrop now fades in with it.
- **Left out on purpose:** staggered list entrances, numbers that count up, pages that slide. Each looks good once and is a delay on the hundredth use.
- **The rule** names the two kinds of motion allowed (something in flight, something arriving) and lists each; anything else needs a decision.
- **Checked here:** lint, format, type check, 1,281 tests, build. In Chromium, each element's computed animation as it appears (page `fade-in`, row `row-open`, list `list-in`, dialog `dialog-in`, backdrop `fade-in`), and a dialog 400 ms later with no transform, full opacity and focus inside it; with reduced motion emulated every one is `none`. Not checked: how it feels on a slow machine, a real phone, or with a screen reader, and the e2e specs, which CI runs.

## Review of #383 (Copilot), and its first e2e run: what is placed from a box measures again when an arrival ends (2026-11-15)

- **One cause, found twice.** A dialog that settles into place is scaled for 180 ms, and so is every box inside it. Copilot: a `Select` opened in that window placed its list from the scaled trigger and kept that place and width after the dialog settled; a tooltip opened on an option while its list dropped in did the same. The `e2e` job: a spec that compares a dialog's button heights measured them mid-way (31.3109 against 31.3111, both short of 32).
- **`lib/settled.ts:useSettled`** changes each time an animation ends anywhere on the page while a list or tooltip is open, and both placements (`useAnchoredList`, `Tooltip`'s bubble) run again on it. They still close on a scroll or a resize, which a person causes; an arrival ending is not theirs, so it re-places. Tried in Chromium with a select opened while its dialog was at `scale(0.96)`: after it settled the list sat at the trigger's left edge, 4px under it, as wide as it.
- **The spec waits for the dialog to arrive** (`getAnimations({ subtree: true })`, each `finished`) before measuring. The heights it compares are the settled ones, which is what it was written to compare.
- **Not done:** dropping the scale for a plain fade, which would remove the cause. The settle was the maintainer's choice from the examples, and a rule for anything that places itself from a box now covers the next arrival that moves one (a row growing open moves what is below it).

## A floating sidebar, and water behind the pages (2026-11-15)

- **Asked for by the maintainer,** and chosen from a live preview of the shell with each option: the sidebar rounded and off the window's edge, and the sign-in page's waves behind the app's pages too.
- **The sidebar** is rounded (`--radius-lg`), outlined all round, and `--space-2` (8px) in from the window's left, top and bottom, as the full sidebar and as the icon rail. The maintainer's first figure was about 5px; of the two that fit the 4px grid, 4px read as a misalignment in the preview and 8px as a choice. Flush to the page on its right: 8px there too was offered and not taken. The drawer below 1024px stays flush and square, since it slides over the page from the window's edge. Measured in Chromium: 8px on three sides at 1440px, and the drawer at 0 with no radius.
- **The waves as the sign-in page has them could not go behind pages.** There, one card sits over them. Here, text sits straight on the page (titles, filter labels, a pager's counts) and cards must stay told from it. Measured: on the light theme `--muted` is 3.89:1 on `--wave-3` and 4.30:1 on `--wave-2`, under the 4.5:1 every text token keeps; on the dark theme a card is 1.02:1 against `--wave-2`. And a page scrolling over the accent crest line puts a bright line through its text.
- **So the app has its own, fainter:** two waves (`--wave-soft-1/2`), no crest, 34% of the window's height, fixed to its foot behind everything (`z-index: -1`, so no page element's stacking changes). `--muted` on them: 4.78 and 4.60 on the light theme, 5.81 and 5.61 on the dark. A card against them is 1.19 and 1.23 on the light theme, 1.07 and 1.03 on the dark, where a card is told from the page by its outline as much as its fill already (1.11 on `--bg`).
- **The rule** that the page has no drawing behind it outside sign-in now names both. The waves are hidden in print and under forced colors, where they are decoration in colors that are not the system's.
- **The page is 8px narrower** beside the sidebar. At 1024px, where the rail's lists were fitted to a 920px frame, the pipelines and audit tables still fit in 912px with one row each (measured with stubbed rows); the API keys table was not measured, and the e2e spec that checks all three runs in CI.
- **Checked here:** lint, format, type check, 1,286 tests, build; screenshots at 1440px in both themes, of the rail at 1100px and of the open drawer at 800px. Not checked: a real phone, print, forced colors.

## Review of #388 (Copilot): the light theme's waves are lighter than the page (2026-11-15)

- **The record above is wrong about the light theme.** It says every text token keeps 4.5:1 on the two soft tones; only `--muted` and `--text-2` were measured. Measured now, all of them: on `#e3e8ee`, `--accent` was 4.22:1, `--ok` 4.40, `--warn` 4.42 and `--danger` 4.39, and `--accent` was 4.38 on `#e8ecf1` as well. A page-level error message over the waves failed.
- **No darker tone can pass:** `--accent` has 4.59:1 on `--bg` itself, so there is no room under the page's own color. The light theme's waves are therefore lighter than the page (`#f2f4f7`, `#f6f8fa`): every text token has more contrast on them than on `--bg`. What gives is the card, which is white: 1.10:1 and 1.07:1 against them, where it has 1.13:1 on `--bg`. A light-theme card has an outline and a shadow as well. The dark theme's tones are unchanged; every text token there was measured for the first record.
- **The rule** now says to measure a change against all the text tokens and names the four that were missed.

## A crest line on the app's waves (2026-11-15)

- **Asked for by the maintainer:** on the dark theme the two soft waves were close to invisible (1.07:1 and 1.03:1 against a card, 1.05:1 and 1.09:1 against the page), and the sign-in page's green line, faded like the waves, would give them an edge.
- **The first record left the crest out** because a page scrolling over the accent line puts a bright line through its text. That holds for `--accent-line`. It does not hold for a line every text token keeps 4.5:1 on, which is what this one is: the rule for the two tones, applied to the line.
- **Dark theme:** `--wave-soft-crest` is `#222e0b`, the accent's hue at the lightest tone `--muted` allows (4.50:1; every other text token has more). 1.25:1 against the wave it edges: visible, and faint. A brighter line was measured and not taken: `#33451a` puts `--muted` at 3.28:1 and `#4a6620` at 2.05:1.
- **Light theme:** there is no room for a darker line, as there was none for darker waves (`--accent` has 4.59:1 on `--bg`). So the line is as light as the page and told by its color instead: `#e1f7b7`, where `--accent` has 4.50:1 and every other text token more. 1.02:1 against the page in luminance, and plainly green in the screenshot.
- **The line** follows the top edge of the front wave, 2px, not scaled with the drawing (`vector-effect`), as the sign-in page's is. Hidden with the waves in print and forced colors.
- **Checked here:** lint, format, type check, the unit tests, build; screenshots at 1440px in both themes, and of a table's pager over the waves. Not checked: a real display's rendering of a 1.02:1 line told by hue, color-vision deficiencies, print, forced colors.

## The light theme's waves go darker, and six text tokens with them (2026-11-15)

- **Asked for by the maintainer,** who chose it from rendered samples: the light theme's waves and crest a little darker, where the two records above had made them lighter than the page because no darker tone passed.
- **No darker tone passed with the text tokens as they were:** six of them sat within 0.4 of 4.5:1 on `--bg`. So the tokens moved instead, each by the least that reaches 4.5:1 on the new crest, the darkest of the three: `--muted` `#5c6878` to `#586373`, `--accent` `#4b790f` to `#446d0e` (and the `rgba` of `--accent-soft` and `--accent-line`), `--ok` `#137a3a` to `#127136`, `--warn` `#ab4f09` to `#9f4a08`, `--danger` `#cf2020` to `#c01e1e`, `--info` `#0369a1` to `#03679e`. Text is darker, so more legible, on every other light surface too; white on the `--accent` and `--danger` fills is 6.11:1 and 6.09:1.
- **The waves** are `#e8ecf1` and `#e3e8ee` (1.05:1 and 1.09:1 against the page; a white card is 1.19:1 and 1.23:1 against them, more than its 1.13:1 on the page) and the crest `#cfe6ab` (1.10:1 against the wave it edges). Measured, all twelve text tokens on all three: the lowest is `--warn` on the crest at 4.50:1, then `--muted` 4.51, `--accent`, `--ok` and `--danger` 4.52, `--info` 4.53. There is no room left: the next step darker moves the tokens again.
- **The logo's arc is `--accent`** (`docs/brand/README.md`), so it moved with it, the maintainer's choice over a second green: the mark, the lockup, the guide's logo and both favicons now carry `#446d0e` on a light page. The dark page's arc is unchanged.
- **The dark theme** is as the record above left it.
- **Checked here:** lint, format, type check, the unit tests, both builds (the SPA and the guide); a screenshot at 1440px on the light theme. Not checked: every light-theme screen by eye for the six tokens, color-vision deficiencies, print, forced colors, a real display.

## Rows move when a list is re-sorted: the Harbor style (2026-11-17)

- **Asked for by the maintainer:** data tables that feel polished, sortable with subtle motion, and a fresh look at every element. Five styles were mocked up on a design canvas, each with the same working components (the pipelines table, cards, selects, buttons, fields, switches, pills, tags, a dialog, a toast, loading and paging): Harbor (today's look, tightened), Graphite (borderless neutral grey), Lantern (light first, lime primary), Night Shift (dense, no motion) and Tide (soft and rounded). **Harbor was chosen.**
- **What Harbor changes:** today's tokens stay. A whole list's rows move to their new places when its order changes, instead of jumping there, and a row newly shown fades in (`lib/useRowSlide`, `--dur-enter` and `--ease`, read from the stylesheet). A sort heading has one arrow that turns in place for a descending order. Only the pipelines list is sorted in the browser, so it is the one table that uses it.
- **A third kind of motion.** The rule allowed motion that says something is in flight or something arrived; a reorder is neither. It is a move the eye can follow from the old place to the new, which is the point: after a sort you can see where the row you were looking at went. Still nothing animates away: a row a filter hides goes at once.
- **How:** the hook keeps each row's offset inside the table (`offsetTop`, so a scroll between two orders isn't a move), and when the order changes it plays each moved row from its old offset to its new one with `element.animate`. A resize measures again, since rewrapped rows would otherwise read as moved. The first rows (after the skeleton or an empty list) don't move.
- **Reduced motion:** the stylesheet's `reduce` block stops CSS animations and transitions only; script animations aren't CSS, so the hook checks `prefers-reduced-motion` itself and moves nothing.
- **Left from the mockup, on purpose:** its 2px focus ring; the app keeps its one 1px ring ("One thin focus ring" in `web.md`).
- **Tested** under jsdom with stubbed offsets and `animate`: no move on first arrival or an unchanged order, the right offset for each moved row, a fade for a new one, nothing with reduced motion. In Chromium against a mocked API, only the moved rows animated, over 180ms, and none with reduced motion.

## Comfortable and compact rows, per user (2026-11-17)

- **Asked for by the maintainer** after Harbor: the mockup's Comfortable/Compact switch, remembered per user and switchable at any time.
- **Where it is kept:** in the browser, under a key per user id (`dr-density:<id>`), chosen by the maintainer over the server. It is the theme's mechanism, so display preferences live in one place; it doesn't follow a user to another browser. Keeping it with the account would have needed a migration, a `/me` route and the theme moved too.
- **What it changes:** every `table.grid`, from one attribute on the root (`data-density`), so all lists agree. Compact is 28px rows, and 32px for rows with buttons, whose icon buttons go from 28 to 24px: the 8px between the buttons of neighboring rows stays what the comfortable 40 and 28 give (the reason rows with buttons are 40, "Drift from the design system" above).
- **The control** is the existing preset chips (`.chip-presets`, the schedule's), not the mockup's segmented control, so there is one toggle-button style. It ends the filter row of every list that has one (pipelines, connections, runs, a pipeline's runs, sent alerts, the audit log, users, API keys); lists without one follow the choice. Hidden on a phone, where lists are cards.
- **The store** is a module with `useSyncExternalStore`, so every toggle on screen agrees; Layout loads the signed-in user's choice and puts it back to comfortable on signing out.
- **Checked here:** 1,302 tests under jsdom, and in Chromium against a mocked API: rows 40 to 32px and row buttons 28 to 24px on Compact, kept after a reload, the same choice on the Runs page, back on Comfortable, and no toggle at phone width.

## The sidebar under Harbor: fills and a marker that moves (2026-11-17)

- **Asked for by the maintainer:** the look and feel changes as a whole, so the sidebar comes with Harbor. Chosen from a board on the design canvas that set today's sidebar beside this one, full and as the rail: all three changes, the slide included.
- **The page's link is filled** with `--highlight`, the fill of a chosen row, under its 2px accent bar, accent icon and semibold name. The design-system entry at the top of this file left links unfilled because a fill "sat oddly on the honeycomb"; the honeycomb went on 2026-11-10 ("Layered surfaces, a night sidebar and no honeycomb"), so the reason had gone with it.
- **A hovered link fills** with `--surface-2`, as a hovered icon button does; before, only its text brightened. The page's own link doesn't take the hover fill, which would hide its marker.
- **The marker moves** to the new page's link over `--dur-enter`, fill and bar together: Harbor's rule that a thing moves to its new place instead of jumping, applied to the menu, and the motion rule's *Reordering* kind now names it. One element (`.nav-mark`) in the `nav`, placed on the `aria-current` link by `lib/useMarkSlide` and moved by its own CSS transition on `transform`. Under the links' text, never over it: the `nav` is its own stacking context and the marker sits at `z-index: -1` in it, since a marker inside a later link, sliding up, painted over the links it crossed. A resize places it at once, so moving between the full sidebar, the rail and the drawer isn't read as a move; the first marker, and one after a page no link marks, arrives in place.
- **No new tokens:** the night scope already sets `--highlight` and `--surface-2`.
- **Contrast** on the two fills, the night's: `--highlight` (#151d15) under `--text` 15.7:1, `--text-2` 9.0, `--muted` 5.4, `--accent` 13.2; `--surface-2` (#151c25) under the same 15.6, 8.9, 5.4 and 13.2.
- **Unchanged:** the night panel, floating 8px in; the sections and their headings; icons, widths; the rail, the drawer and the footer.
- **Checked here:** five tests of the hook under jsdom (no move on arrival, the right offset each way, none under the same link, none after an unmarked page, none with reduced motion). In Chromium against a mocked API: the marker went from Pipelines to Runs (150 to 222px) over about 180ms, began from the rail's own position after a resize to 1100px, did not move with reduced motion; the fill is the night `--highlight`, the hover fill `#151c25`; no page errors.
- **Not retaken:** the guide's screenshots, every one of which shows the sidebar. The stack couldn't be built where this was written (the image builds had no route to their package mirrors), so they still show unfilled links until `npm run screenshots` is run against a fresh stack.
- **Changed in review (Copilot, #408):** the first build rendered a marker inside the active link and slid it with `element.animate` from the last link's place, measuring the marker itself. A page chosen mid-slide jumped it to the last destination before the next slide (the new link's marker was a new element), and a page under the same link mid-slide measured the marker part-way and slid it back. Now there is one marker for the whole menu, moved by a transition, which starts from wherever it is drawn, and it is measured from the link, which never moves. A transition, not a script animation, so the stylesheet's reduce block stops it, as it does every transition.
- **The row slide, from the same review:** a sort chosen mid-slide jumped each row to its last destination before sliding to the new order: the offsets kept were layout places, not where the rows were drawn. Each row now starts from its layout place plus the translation its running slide draws it at (its computed transform), and that slide is canceled first. Rows are reordered, not moved, so they keep their script animation.

## Lists in cards, with a Refresh (2026-11-17)

- **Asked for by the maintainer,** running the app after #408: the Harbor mockup put each list's filters and table in one card with a Refresh at the end of the filter row; the app still had the filters and the pager on the page around a table that was its own framed box.
- **One card per list** (`div.list-card`): the filter row along the top, under a `--border` line; the table, which gives its outline, corners and shadow to the card; the pager along the foot, over a line. The scroll frame takes the card's inner corners where it is first or last, since its scroll clips the rows' fills; the card itself is never `overflow: hidden`, which would cut an open `Select`'s list in the filter row. The last row loses its hairline, which doubled the card's edge or the pager's line. A load error stays above the card; the audit log's download status moved above it too, beside the button it reports on.
- **Where:** pipelines, connections, runs, a pipeline's run history, sent alerts, the audit log, users and API keys: every list with a filter row or a pager. A table with neither (the alert channels, roles, the Catalog's columns) keeps its own frame, which already reads as a card.
- **A phone** keeps what it had: its rows are cards, so the list's card gives up its surface, and the filter row and pager sit on the page.
- **Refresh** (`components/RefreshButton`), last in the filter row after the density switch: the Catalog pane's icon button and tooltip, chosen by the maintainer over the mockup's labeled button so the app has one refresh control. It is busy as the test button is (spinner, "Refreshing…", `disabled`, `aria-busy`) until the list's own load answers: each list's load now returns its request's promise, which needed the Runs and audit log effects turned into load functions. It reads the list as filtered and paged; a failure lands in the list's error slot like any load's.
- **One Compact toggle, not two chips (asked for by the maintainer the same day):** the switch of #408 was a Comfortable and a Compact chip, 196px. It is now one Compact chip, pressed for compact rows (`aria-pressed`), and comfortable when it isn't, to take less of the filter row. Measured before: at 1280px the Pipelines filter row (name, status, connection, and the Sort list shown below 1600px) needed 993px of a 984px row, so it had wrapped onto a second line since #408; with the card's padding and Refresh, 1037 of 950. With the one 75px toggle it needs 917 of 950, and the audit log 911: every list's filter row is one line at 1440, 1280 and 1100px.
- **Checked here:** 103 files / 1,310 tests (two new for the button); in Chromium, the toggle pressed gave 32px rows and unpressed 40px; and against a mocked API at 1440 in both themes, 1280, 1100 and 390px: the card's 1px outline, 8px corners and shadow, the table with none of its own, Refresh busy until its request answered and ready after, the phone's rows as cards with no card around them; no page errors.

## The rest of the Harbor board (2026-11-17)

- **Asked for by the maintainer:** go back over the Harbor board and build what had been left out, the create buttons inside the list cards first, and the form controls the board showed, in the wizard too. Compared element by element, the board against the app; the maintainer chose all four groups below, help under the field over the ⓘ tip, and a visible label with a search glass on the name filter.
- **Lists.** The create button moved from the page heading into the card, last in the filter row, a primary `.btn` with a plus (`PlusIcon`): pipelines, connections, users, API keys, roles and alert channels, the last two now cards with a toolbar of their own; the audit log's Download CSV went the same way. The API keys toolbar shows without keys too, since it holds the button. The switch, Refresh and the create button are one group (`.list-actions`) that wraps whole: at 1440px every list is one line (pipelines 1062px of 1110), and at 1280 and 1100 the pipelines and audit log groups, whose four labeled filters need 1062 and 1030px of 950, move together onto a second line at the right. The card's toolbar gap is the board's 12px. A list whole in the browser has a foot (`components/ListFoot`): "2 of 24 pipelines", and the chosen order. Headings are `--row-h-actions` tall in medium weight, so they follow the density, 40px and 32px compact, where they were 32px regular. The name filter keeps its visible word, a visible label being the accessible choice the maintainer took over the board's placeholder, and gains the board's search glass. Cell padding stayed 12px, not the board's 16: the rail's tables were fitted to 920px at 1024 (`e2e/rail.spec.ts`).
- **Buttons and toasts.** The board's secondary button was mostly there already, as three things: a form's and the wizard's other actions (`button.link`) and a dialog's Cancel at 32px, outlined in the faint `--border`, and `.btn-ghost` at 28px for pagers and small actions. Now one rule, `.btn-secondary` joining those selectors, outlined in `--border-container` as on the board; `.btn-ghost` stays its small form, and the audit log's Download CSV, alone in a toolbar of 32px controls, is `.btn-secondary`. A busy button shows the spinner beside its words (`components/BusyLabel`: "Saving…", "Creating…", "Preparing…"), where it only changed its words. A toast's status is an icon, a check or a mark in a ring in `--ok` or `--danger`, in place of a 6px dot. The board's toast also had a second line; no message the app raises has one (each is "name: what happened"), so the toast has no slot for it.
- **Wizard and forms.** Help moved from the ⓘ tip beside a label to a line under the field (`components/FieldHelp`), always shown, the control's description, as the board had it: the maintainer's choice over the rule from UX review UX-15. That review's finding still holds and is kept: help never inside the label, whose text is the field's name. The tip component and its styles are gone, so there is one way; the wizard's own hints that were already under their fields (rows per run, the retry count, a duration's hint) are `FieldHelp` too. A field's own error now outlines it in `--danger` (`aria-invalid`) and is part of its description, under its help. Two or three short choices are a segmented control (`components/Segmented`): radios underneath, so arrow keys and a screen reader treat it as the radio group it is, the chosen segment raised on a new `--segment-on` token (the board's values; the night's is its strong border) and outlined in forced colors, the focus ring drawn on the segment as the switch draws it on its track. That covers a duration's minutes or hours (a Select of two before) and a schema's two-value choices (Blob Storage's listing or change feed, fields or payload); SSL mode's six values, the file formats and the drivers stay a row of radios, which a segmented control would push past a 320px form column. The wizard's strategies keep their option cards: each choice there needs its description. An on/off setting is a switch row, its name and help at the start and the switch at the end, in forms and dialogs, where the switch sat under its name.
- **Checked** on a page rendering the schedule fields, the retry fields and the connection form (taken down after): help under each field, the over-long retry delay and the retry count outlined in --danger with their messages under them, the unit segmented 32px tall and moved by arrow keys, Rows from segmented, Encrypt a switch row, SSL mode radios; no page errors.
- **Overview and detail.** The Overview's figures are the board's metric cards: each its own card (`.metric-cards`), four to a row, its seven as four and three, three below 1024px, two on a phone, where the strip had been one surface divided by hairlines; the label, figure and note keep their styles, shared with the strip, which stays inside a pipeline's settings card as its totals. Checked at 1440 and 390px. The board's detail card had a head with the pipeline's name and its status; on the pipeline's page the heading already carries both (its breadcrumb, the page's `h1`, and the status under it), so a card head would say each twice, and moving them out of the heading would break the rule that a detail page is headed by its breadcrumb. Not built; raised with the maintainer.

