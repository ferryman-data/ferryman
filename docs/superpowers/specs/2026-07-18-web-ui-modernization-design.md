# Web UI Modernization — Design

2026-07-18. Validated with the user via visual mockups (sidebar, stats, tables, combined preview).

## Goal

The SPA's dark theme and lime palette stay, but the rendering style reads ~5 years old:
glows, gradient surfaces, glossy buttons, bordered uppercase pills, ALL-CAPS tracked
labels, fly-in animations. Rework to a flat, matte, denser 2026 idiom (Linear/Vercel
flavor) while keeping the existing IA, palette, and fonts.

## User-validated decisions

1. **Scope: bolder rework** — flatten + sharpen everywhere, plus layout-level changes
   (sidebar, stat cards, table density). Touches TSX, not just CSS.
2. **App frame: refined sidebar** — keep the left sidebar IA; add small line icons;
   active item = neutral surface background with lime icon (not lime-tinted background,
   no glowing edge bar).
3. **Overview stats: metrics strip** — one flat full-width strip with five equal cells
   separated by hairlines (Records extracted · Records written · Pipelines · Succeeded ·
   Failed). Replaces the two glowing hero cards + three tiles.
4. **Tables/status: quiet** — sentence-case headers, denser rows, status = colored dot +
   plain text (no border, no pill background, no uppercase mono).

## Design

### Tokens (`web/src/index.css`)

- Radii: `--r` 9px → 6px, `--r-lg` 14px → 8px. `--r-pill` kept only where a circle is
  wanted (switch track).
- Shadows: `--shadow` / `--shadow-sm` reduced to near-nothing (flat surfaces + 1px
  borders carry depth). No inset white highlights anywhere.
- `--accent-glow` removed along with all its uses (button glow, brand dot glow, nav bar
  glow, login glyph drop-shadow).
- Palette, fonts, and the light-theme token block stay; light theme gets the same
  flattening because the component rules (not the tokens) change.

### App shell (`Layout.tsx` + CSS)

- Nav items get inline SVG line icons (grid, lines, plug/circle, clock — 14px,
  `stroke=currentColor`, defined in `Layout.tsx`; no icon library dependency).
- Active state: `--surface-2`-style neutral background, text `--text`, icon lime.
  Remove the glowing left edge bar and the lime-tinted active background.
- Sidebar: flat `--surface` (no gradient), hairline right border. Brand dot loses its
  glow ring. Footer email stays mono/muted.
- Narrow-viewport top-bar collapse behavior unchanged.

### Overview (`Overview.tsx` + CSS)

- Replace `.stat-hero` + `.stat-row` markup with one `.metric-strip` of five `.cell`s
  (label, number, small sub-line). Failed cell number is `--danger` when non-zero,
  Succeeded `--ok`. Number size ~1.7rem — big enough to scan, no hero scale.
- Remove the radial glow blob (`.stat-big::after`) and the `rise` entrance animations.
- `.label` section headings ("Recent runs") become sentence case, no letter-spacing.
- Legacy `.tiles`/`.stat-*` CSS blocks deleted once no callers remain.

### Tables (CSS)

- Headers: sentence case — drop `text-transform: uppercase` and wide letter-spacing;
  keep muted color, 0.72rem, medium weight, on a flat header row.
- Row padding tightened (9px → 7px vertical). Hairline row separators stay.
- Row-name links: default `--text` medium-weight, accent color only on hover, no
  underline at rest.

### Status (`lib/runs.ts`, `RunsTable.tsx`, CSS)

- `.pill` restyled to dot + text: no background, border, or uppercase; `::before` dot
  keeps the per-state color; text is `--text-2`. The `running` state keeps its pulse
  animation on the dot (useful liveness signal).
- New `statusLabel(status)` helper in `lib/runs.ts` mapping enum values to display text:
  the actual state, sentence-cased (`SUCCEEDED → Succeeded`, `CONFIG_ERROR → Config
  error`, `QUEUED → Queued`, `MERGING → Merging`). Color grouping is unchanged —
  `statusClass` still maps all in-flight states to the `running` (info-blue) class.
  `RunsTable` renders `statusLabel(r.status)` instead of the raw enum. `statusClass`
  class names unchanged (existing tests keep passing); new unit tests for `statusLabel`.
- The ACTIVE/source/destination tags elsewhere (`.tag`, pipeline status pill on the
  Pipelines page, connection role) follow the same treatment: `.tag` keeps mono but
  loses its border (tinted background only); boolean-ish statuses use dot + text.

### Buttons & inputs (CSS)

- Primary: flat lime fill, `--r` radius, no inset highlight, no glow shadow. Hover =
  `--accent-2` fill only. Active = no translate.
- Ghost/secondary: flat `--surface-2` + hairline border, unchanged semantics.
- Inputs/selects/radios/chips/switch: flat surfaces, existing focus ring kept.

### Wizard & forms (CSS)

- `.opt` / `.radio-inline` / `.chip`: flat, selected state = lime border + faint tint
  (as today, minus any glow). Step indicator stays mono but active step reads lime with
  no added weight tricks; done steps `--ok`.

### Login (CSS)

- Card: flat `--surface`, hairline border, minimal shadow, no gradient, no rise
  animation. Background keeps the faint grid mask but drops the lime/cyan aurora
  radials. Logo glyph loses its drop-shadow glow.

### Motion

- Delete `rise` keyframes and all staggered `animation-delay`s. Keep 150ms color/border
  transitions and the running-dot pulse. `prefers-reduced-motion` rule stays.

## Out of scope

- The SPA deep-link/API route collision found during review (hard-loading `/pipelines`
  returns API JSON) — separate task already spawned.
- Any functional/API changes, responsive breakpoints, new pages, connection-edit work.

## Verification

- `cd web && npm run build && npm test` green (includes new `statusLabel` tests).
- `docker compose up --build -d web`, then a browser pass over Login, Overview,
  Pipelines, Connections, Runs, pipeline detail, and the wizard — in dark and light
  themes — checking: no glows/gradients remain, strip and dot-status render, tables
  denser, nav icons + active state correct.
