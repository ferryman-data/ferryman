# Honeycomb Backdrop — Design

2026-08-04. Validated with visual mockups at real scale (three mask placements shown with
identical pattern CSS; corner bloom selected).

## Goal

Give the main content area a mechanical, engineered texture instead of a flat void, without
it reading as uniform wallpaper or competing with data.

User-validated decisions:

1. **Static spatial fade**, not animated — the pattern dissolves across space via a mask.
   Nothing moves, so there is no motion behind dense tables and no
   `prefers-reduced-motion` fallback to maintain.
2. **Subtle texture** — barely-there hairlines, neutral (not lime-tinted).
3. **Corner bloom, top-right** — densest at the upper right, dissolving toward the centre
   and left, keeping the texture out of the reading path (content flows top-left) and
   filling the dead space beside page headers.

## Implementation

Entirely CSS in `web/src/index.css`. No markup, component, or dependency changes.

### The layer

`.content::before`:

- `content: ''`, `position: fixed`, `inset: 0`, `z-index: -1`, `pointer-events: none`.
- `background-image`: a tileable hexagon SVG as an inline `data:` URI (no asset file, no
  network request), stroke `%23ffffff`, `stroke-width` 1.5, viewBox `0 0 56 100`.
- `background-size: 34px 60px` — small enough to read as texture, not decoration.
- `opacity: 0.085` in dark theme.

### The fade

```css
mask-image: radial-gradient(min(58vw, 900px) min(52vh, 560px) at 100% 0%,
  #000 0%, rgba(0,0,0,.55) 45%, transparent 78%);
```

with the matching `-webkit-mask-image` for Safari. Full strength at the top-right corner,
~55% at the midpoint, gone by 78% — a hard geometric grid dissolving through a smooth
falloff.

The radius is viewport-relative rather than a fixed pixel size: a fixed bloom keeps its
absolute size as the window grows, so it covers proportionally less of a wide screen than
of the mockup it was approved at. `min()` caps it so it does not become overwhelming on
ultrawide displays.

### Positioning rationale

`position: fixed` anchors the layer to the viewport rather than the scroll content. An
absolutely-positioned layer inside `.content` (which is `overflow: auto`) would either
scroll away on a long Runs list or have to stretch to the full scroll height. Fixed keeps
the bloom anchored where the page header is.

The sidebar is opaque (`background: var(--surface)`) at every breakpoint — including the
narrow breakpoint where it becomes a top bar — so a viewport-spanning layer cannot leak
past it.

`z-index: -1` paints above the `body` background and below all content. `body` sets
`background: var(--bg)`; `.app` and `.content` set none. **Verify during implementation
that no ancestor creates a stacking context that traps the layer** — that is the classic
failure mode for this technique and it must be confirmed in the browser, not assumed.

### Light theme

`:root[data-theme='light'] .content::before` overrides the SVG stroke to a dark value
(`%230f120c`) and lowers opacity to `0.05`, since dark-on-light reads stronger than
light-on-dark at equal alpha.

## Accent wash (added 2026-08-05)

Validated with mockups comparing a corner-concentrated lime stroke, a soft wash, and a
fully lime-tinted pattern. Chosen: **neutral geometry over a soft accent wash** — the
hairlines stay neutral and only the atmosphere is tinted, so the pattern still reads as
engineered rather than glowing.

`.content::after` carries a radial `color-mix(in srgb, var(--accent) var(--hex-wash),
transparent)` gradient at `z-index: -2`, behind the hexes at `-1`. `--hex-wash` is 10% in
dark and 7% in light, so each theme dials strength without repeating the gradient, and the
colour tracks the accent token automatically.

## Scattered patches (added 2026-08-06)

The top-right bloom is kept and four more mask layers are appended, at varied size and
strength: a large patch lower-left, then progressively fainter ones. Mask layers
composite additively (`mask-composite: add` is the initial value), so each gradient
reveals its own region independently.

The arrangement is **fixed, not randomised**. CSS cannot randomise, and re-rolling
positions per page load would make the background feel unstable; a fixed but irregular
arrangement is what reads as organic. The accent wash gains a second, weaker spot
(`--hex-wash-spot`) under the largest patch so colour follows the pattern.

Patches sit behind cards and tables, so they only show in empty space — more visible on a
sparse page like Connections than on a full Runs table.

## Login colour cycle (added 2026-08-06)

The **login page only** cycles hue: its hexes use an accent-stroked tile
(`--hex-pattern-accent`) plus a matching glow on `.login::after`, both running
`hex-cycle` (`filter: hue-rotate(0 → 360deg)`) over 60s. The in-app backdrop is
unchanged and stays static lime.

Login is a cheap place for a continuous animation — it is on screen for seconds, unlike
the dashboard, where the same effect would repaint forever on an always-open tab.

**This exposed a live accessibility bug:** the `prefers-reduced-motion` rule used `*`,
which does **not** match pseudo-elements, so `.pill.running::before`'s pulse ignored the
preference — and this animation would have too. The rule now lists `*, *::before,
*::after`.

## Scope

- Applies to the app's main content area (`.content`) only.
- The login screen keeps its existing grid backdrop; the sidebar stays flat.
- Cards, tables, and toasts have solid backgrounds, so the texture only ever shows in
  empty space.

## Relationship to the flat-matte direction

The 2026-07-18 modernization removed the lime/cyan aurora radials from `body::before`.
This adds decorative background back, deliberately: precise geometry reads as engineered
surface rather than the soft glow that dated the old look. It is neutral-coloured and
static. If it reads as a step backward in the live app, lowering `opacity` or deleting the
two rules reverts it.

## Verification

No unit tests — presentational, no logic. Browser pass:

- Overview, Pipelines, and a long scrolling Runs list, in dark and light.
- Mask falloff is smooth with no visible banding or hard tile seams.
- Nothing renders above content; text contrast is unaffected.
- The layer does not appear over the sidebar or the login screen.
- Confirm via computed styles that the pseudo-element is actually painted (not trapped
  behind an opaque ancestor background).

## Out of scope

- Animation or parallax of any kind.
- Applying the texture to the login screen, sidebar, or card interiors.
- Making pattern scale, colour, or placement configurable.
