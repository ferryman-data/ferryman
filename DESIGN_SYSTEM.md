# Soft Glass: Ferryman's design system

Soft Glass is the design language of Ferryman's web app (`web/`). It is a foundational standard of the application, as its invariants are: every screen is built from it, and a change to it is a decision, never a side effect of a feature.

This document describes the language: its lighting, its materials, its tokens, its components and how they behave. Read it before you create or change any user interface.

It is one of three places, and each holds one thing:

| Where | What it holds |
| --- | --- |
| `DESIGN_SYSTEM.md` (this file) | The language: what the materials are, what the tokens mean, which component to reach for, what needs approval. |
| `web/CLAUDE.md`, "Design system" | The rules a change is checked against, one line each, and the ones Stylelint enforces. |
| `docs/decisions/design-system.md` | Why each rule exists: measurements, review findings and the maintainer's choices, by date. |

The values themselves live in one place only: the token blocks at the top of `web/src/index.css`. This document names tokens and never repeats their values, so it can't disagree with the stylesheet. If this document and `web/CLAUDE.md` disagree, that is a bug in one of them: report it, don't pick one.

## What needs approval

Ask the maintainer before any of these. None is ever done silently, and none is done as part of another change.

- Another UI framework, component library, CSS framework or styling method. The app is React with one hand-written stylesheet, `web/src/index.css`.
- A visual style that is not Soft Glass: a flat or outlined variant of a component, a second look for one page, a vendor's logo or brand color.
- A hardcoded design value. Every color, space, type size, weight, radius, shadow, gradient, blur and duration is a token.
- A new shadow, gradient or blur that is not built from the existing tokens, or a second definition of one that exists.
- A new material, a new light direction, or a new meaning for a color.
- A new token scale, or a step added to an existing one.
- A change that reverses a rule in `web/CLAUDE.md`. Read its record in `docs/decisions/design-system.md` first.

A new component, a new token that fits an existing family, and a new use of an existing pattern need no approval. They need the steps under "Extending the system".

## Principles

1. **One light, from the upper left.** Every highlight is on a top or left edge and every shadow falls down and to the right.
2. **Depth says what a thing is.** Glass holds content, satin can be pressed, a well holds what is typed or chosen. Nothing is raised or pressed in for decoration.
3. **Color is meaning.** The accent says "main action", "on" or "chosen". A status color says a status. Nothing else is colored.
4. **Words are measured, not assumed.** Text keeps 4.5:1 against the pixels really behind it, on every background, in both themes.
5. **One rule per thing.** A component's look is written once, in its own section of the stylesheet. A later rule never restyles an earlier one.
6. **Reuse before you add.** If an existing component can do the job, use it or extend it.

## The lighting model

There is one light source, above and to the left of the screen.

- A raised surface has a light edge along its top and left (an inset highlight) and a soft shadow below and to the right.
- A pressed surface has the reverse: a shadow inside its top and left, and a faint light edge at its bottom right.
- A filled control (a main action) is lit along its top edge and darkens toward its bottom.
- A thing's shadow grows with how far it stands off the page: a button a little, a card more, a dialog most.

Every shadow is a token. `--shadow-xs` is a button, `--glass-shadow` (also `--shadow-sm`) a pane, `--shadow-md` a main action, `--shadow-overlay` what floats. The pressed ones are `--shadow-in`, `--shadow-in-deep` and `--shadow-press`. Never write a `box-shadow` literal in a rule, and never define a shadow whose light comes from another side.

## The material hierarchy

There are five materials, from the back of the screen to the front. A new surface is one of these. It is never a sixth.

| Material | What it is | Tokens | Used for |
| --- | --- | --- | --- |
| **Background** | The page itself: a wash of color the user chooses. | `--bg`, `--env-*`, `data-background` on `<html>` | Behind everything. Nothing else draws behind content. |
| **Glass** | A translucent pane that blurs the background, with a light edge. | `--glass-bg`, `--glass-edge`, `--glass-blur`, `--glass-shadow` | Cards, list cards, metric cards, the sidebar, the top bar, the sign-in slab, notices. |
| **Floating glass** | Thicker glass, over the page. | `--float-bg`, `--float-blur`, `--shadow-overlay`, `--backdrop` | Dialogs, menus, lists, toasts, tooltips, the time and date pickers. |
| **Satin** | An opaque, softly graduated raised surface. | `--satin`, `--satin-on`, `--shadow-xs` | Buttons, icon buttons, unchosen option cards and presets, a diagram's cards, a segmented control's thumb. |
| **Well** | A surface pressed into what holds it. | `--field-bg`, `--shadow-in` | Inputs, Select triggers, a segmented control's track, a switch that is off, trays (a table, a chart, code, a diagram's canvas), and what is chosen (the menu's marker, a chosen row or card). |

Three rules hold the hierarchy together:

- **A pane inside a pane is not glass again.** A card in a card sets its fill and blur back to none. The one exception is a dialog's pinned actions, which cover what scrolls under them.
- **Chips are opaque.** A tag or a status is its tone over `--chip-base`, never see-through: its words must not depend on what shows through the glass.
- **Glass has a solid fallback.** Where the browser has no `backdrop-filter`, or the device asks for reduced transparency, the token blocks swap glass for `--glass-solid`, `--surface` and `--field-solid`, with no blur. Write `backdrop-filter` only through the blur tokens, with its `-webkit-` form first.

## Design tokens

Every value is a token in the `:root` block (the dark theme) or the `:root[data-theme='light']` block of `web/src/index.css`. Stylelint fails a color literal, a unit on spacing, a type size or a radius that is not a token.

| Family | Tokens | Notes |
| --- | --- | --- |
| Spacing | `--space-1` to `--space-12` | A 4px grid. `--gap-actions` between buttons. |
| Type | `--fs-sm` to `--fs-3xl`, each with its `--lh-*` | A rule that sets a size sets its line height. |
| Weight | `--fw-regular`, `--fw-medium`, `--fw-semibold` | No bold. |
| Fonts | `--font-ui` (Inter), `--font-mono` (Geist Mono) | Mono is for identifiers and figures. |
| Control sizes | `--h-xs`, `--h-sm`, `--h-md`, `--h-lg`, `--row-h`, `--row-h-actions`, `--icon-sm/md/lg` | Controls take a height token and center their content. |
| Radii | `--radius-xs`, `--radius-sm`, `--radius-md`, `--radius-lg`, `--radius-tile`, `--radius-pop`, `--radius-dialog`, `--radius-xl`, `--radius-full` | Each has one use, listed in `web/CLAUDE.md`. |
| Surfaces | `--bg`, `--surface`, `--surface-2`, `--surface-3`, `--field-bg`, `--chip-base`, `--code-bg`, `--canvas` | `--surface` is also the solid stand-in for glass in measurements. |
| Glass | `--glass-*`, `--float-*`, `--backdrop`, `--blur-backdrop`, `--satin`, `--satin-on` | See the materials above. |
| Lines | `--border`, `--border-strong`, `--border-container`, `--border-control`, `--hairline` | `--border-control` is a field's outline, held to 3:1. |
| Text | `--text`, `--text-2`, `--muted` | Held to 4.5:1. |
| Accent | `--accent` (ink), `--accent-mark` (fills and the focus ring), `--accent-soft`, `--accent-line`, `--primary-bg`, `--primary-fill`, `--primary-fg`, `--primary-pressed` | See "Color roles". |
| Status | `--ok`, `--warn`, `--danger`, `--info`, `--danger-fill` | A status is a `.pill` that sets `--pill-tone`. |
| Tags | `--tag-blue`, `--tag-violet`, `--tag-magenta`, `--tag-sand` | A tag takes a `tone-*` class. |
| Charts | `--chart-1` to `--chart-7` | In this order. |
| Shadows | `--shadow-xs/sm/md`, `--shadow-overlay`, `--shadow-in`, `--shadow-in-deep`, `--shadow-press`, `--shadow-danger`, `--glass-shadow`, `--knob-shadow`, `--chip-edge`, built from `--shadow-light` and `--shadow-dark` | See the lighting model. |
| Motion | `--dur-*`, `--ease`, `--ease-slide-in`, `--ease-slide-out`, `--t`, `--t-press` | See "Interaction patterns". |
| Backgrounds | `--env-1` to `--env-4`, `--env-pools`, `--env-shape`, `--env-wave`, `--env-still-1`, `--env-still-2` | Only the page's background uses them. |

A token is named for what it is in Soft Glass. When a token stops being used, delete it in the same change, and never add a second token for something one already covers.

## Color roles

- **The accent is a blue, and it means three things.** As ink (`--accent`) it is a link and the name of what is chosen. As a fill it is a main action (`--primary-bg`), a switch that is on and a ticked box or radio (`--accent-mark`), each with white on it. As a ring (`--accent-mark`) it is keyboard focus.
- **The accent is never** a bar, a border that says "chosen", or a fill on a chosen row, card or link. A well and the accent's ink say "chosen".
- **A status color is only a status.** Succeeded, failed, warning and running are `.pill`s. A destructive action says so in `--danger`: as its words, or as the fill of a dialog's confirming button.
- **A tag's hue is its kind,** never a status: a source blue, a destination violet, what removes rows magenta, a connector's name sand.
- **Both themes are designed.** A color token is set in both blocks and measured in both. Light is not dark inverted.

## Typography

Inter for the interface, Geist Mono for identifiers and numbers in tables. Both ship with the app. Nothing is loaded from another host.

Sizes come in pairs with their line heights, from `--fs-sm` (the smallest anything is, a chart's axis included) to `--fs-2xl`, with `--fs-3xl` for the sign-in page's headline alone. A page's and a dialog's title are semibold, a card's title, controls and labels medium, everything else regular.

## Component architecture

The app has one component for each job. Before you write a new one, look in `web/src/components/` and at the classes in `index.css`. Extend what is there: add a prop, a modifier class or a variant. A second component that does what an existing one does is drift.

| Need | Use |
| --- | --- |
| A main action | `.btn` (one to a view) |
| Another action | `.btn-secondary`; small, in a panel or a pager: `.btn-ghost`; an icon alone: `.btn-icon` with a `Tooltip` |
| A destructive action | The same button with `danger`; in a dialog, `ConfirmDialog` |
| A busy button | `BusyLabel` |
| A choice from a list | `Select`; a few choices kept in view: `Segmented`; a described choice: an option card |
| On or off | The switch (`.switch`); a list of ticks: the app's checkbox |
| A date or a time | `DateField`, `TimeField` |
| A panel of content | `.card`; a list with filters and a pager: `.list-card` with `Pagination` and `ListFoot`. Its title is inside it (`.card-title`), never on the background above it. Its toolbar starts with the title and `RefreshButton`, and ends with its filters, its choice of view and its create button, at the right |
| A table | `table.grid` in `TableScroll`, with `SortHeader`, `EmptyRow`, and row actions in `.actions-cell` |
| A number that matters | `MetricCell` in `.metric-cards` |
| A status | `.pill`; a kind or a name: `.tag` |
| A message in the page | `Notice`; after an action: a toast (`useToast`); a failure's text: `ErrorText` |
| A dialog | `ConfirmDialog`, or `.modal` with `.modal-actions` |
| A hint | `Tooltip`, `FieldHelp` |
| Loading | `Skeleton`, `FormSkeleton`, `PageState`, a page's own skeleton (`PipelineDetailSkeleton`, `JobPageSkeleton`). The bars are inside the cards the loaded page has, never on the background |
| A chart | `RunCharts`' patterns, in a tray, in the chart tokens |
| A diagram | `FlowDiagram` |
| An icon | The drawn glyphs in `ActionIcons` and `ConnectorIcon`. One drawing means one thing. Never a vendor's logo. |

A component's structure is the same everywhere: its markup in one `.tsx` file, its look in one section of `index.css` under class names, its state in ARIA attributes the stylesheet reads (`aria-checked`, `aria-expanded`, `aria-disabled`) or a plain class (`on`, `active`). No inline styles for anything a token covers, and no CSS-in-JS.

## Interaction patterns

Every control answers the same way, so nothing has to be learned twice.

| State | What happens |
| --- | --- |
| Rest | Satin and raised, or a well. |
| Pointer over | A raised thing lifts 1px. A table's row is tinted with `--highlight` and does not lift. A filled button is not brightened. |
| Pressed | It settles and presses in (`--shadow-press` or `--shadow-in`), quickly (`--dur-press`). |
| Keyboard focus | The one focus ring, `--focus-ring` wide in `--accent-mark`, on everything. Never removed, never a second style. |
| Chosen | A well, with the name in `--accent`. |
| On | Filled with `--accent-mark`, the knob or tick white. |
| Disabled | Its fill and shadow drop. It never looks pressable or editable. |
| Busy | The spinner beside what it is doing. |

Motion is short and has a purpose. What can be pressed eases between raised and pressed (`--t-press`). What arrives fades in and settles (`--dur-enter`). What leaves eases away (`--dur-fast`). Lists reorder by sliding. Charts draw once from the left. Refresh's arrow goes once round when pressed. Nothing else moves: no staggered lists, counting numbers, sliding pages or shimmer. `prefers-reduced-motion` stops all of it through one block in the stylesheet. The full list of what may move is the Motion rule in `web/CLAUDE.md`.

## Backgrounds

The user chooses what is drawn behind the pages in the account menu: Waves (the default), Beams, Still or Bubbles. The choice is kept with the account, as the theme is. The sign-in page always shows Still.

A background is the page's alone. It stays fixed while the page scrolls, it is dropped with forced colors, and it does not print. A new one is measured as the four are before it ships: every run of text on every page, in both themes.

## Accessibility

- Text keeps at least 4.5:1, controls' edges and marks at least 3:1. Glass has no one color, so a token is measured against the solid stand-ins and against the pixels on the real pages over each background.
- White on a fill is measured at the fill's lightest stop.
- A state is never told by color alone: a status has its words and a dot, a toast its icon, a chosen thing its well.
- Everything works by keyboard, and focus is always visible.
- A state shown by a fill alone gets an outline or a system color in the `forced-colors` block.
- Reduced motion and reduced transparency are both honored.

## Extending the system

When a screen needs something new:

1. **Look for it first.** Check the table above, `web/src/components/` and `index.css`. Reuse it, or extend it with a prop or a modifier.
2. **Pick its material.** It is glass, floating glass, satin or a well. If none fits, stop and ask.
3. **Build it from tokens.** If a value is missing, add a token to the right family in both theme blocks, with what it is for and its measured contrast beside it. If no family fits, stop and ask.
4. **Write its look once,** in its own section of `index.css`, in class names, with every state from the table above.
5. **Check it** in both themes, over more than one background, by keyboard, at a phone's width, with reduced motion. Measure its text.
6. **Record it.** A new rule is one line in `web/CLAUDE.md` and a dated section in `docs/decisions/design-system.md`. If the component is one others will reach for, add it to the table above.
