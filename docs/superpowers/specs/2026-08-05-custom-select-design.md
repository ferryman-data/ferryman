# Custom Select — Design

2026-08-05. Validated conversationally. Replaces the app's native `<select>` elements with
one shared listbox component so the open option list matches the rest of the UI.

## Goal

The closed `<select>` is already styled, but its option popup is drawn by the browser/OS
and cannot be reached by CSS, so every dropdown breaks the app's visual language the
moment it opens.

## User-validated decisions

1. **Custom listbox component**, not CSS-only progressive enhancement. `appearance:
   base-select` would keep native accessibility and mobile pickers, but it is only
   supported in Chromium (and I have not verified the exact version), so the popup would
   remain unstyled in other browsers — which defeats the goal.
2. **Plain listbox only** — single select, click or keyboard. No search/filtering,
   multi-select, or option groups.

**Accepted trade-off:** on touch devices this replaces the native picker, which is a
downgrade. The app is an internal admin tool, so consistency was judged more valuable.
The component boundary makes a later desktop/touch hybrid a small change.

## Component: `web/src/components/Select.tsx`

```ts
export interface SelectOption {
  value: string
  label: string
  title?: string          // hover description, used by the status filter
}

interface Props {
  value: string
  options: SelectOption[]
  onChange: (value: string) => void
  placeholder?: string    // shown when value is '' — e.g. "Select a table…"
  id?: string
  disabled?: boolean
  ariaLabel?: string
}
```

The API mirrors what the native selects already do, so call sites change minimally.

### Structure

- Trigger: `<button type="button" role="combobox" aria-expanded aria-haspopup="listbox"
  aria-controls={listId}>` showing the selected option's label (or the placeholder) plus
  a chevron.
- List: `<ul role="listbox" id={listId}>` of `<li role="option" aria-selected>`.
- The trigger reuses the existing input styling so the **closed** state is unchanged from
  today. The open list uses `--surface-2`, a hairline border, `--r-lg`, and `--shadow`;
  the active option sits on `--accent-soft`, and the selected option carries the accent —
  the same language as the wizard's option cards.

### Keyboard

A native select gives these away for free; the component must reimplement them:

- `Enter` / `Space` / `ArrowDown` / `ArrowUp` on the closed trigger opens the list.
- `ArrowDown` / `ArrowUp` move the active option; `Home` / `End` jump to first/last.
- `Enter` selects the active option and closes; `Escape` closes without selecting.
- `Tab` closes.
- Printable characters do prefix typeahead (a ~500ms buffer), since losing it would be a
  real regression on longer lists such as the table picker.

Focus stays on the trigger throughout; the active option is tracked with
`aria-activedescendant` rather than moving DOM focus. Closing always returns focus to the
trigger.

### Positioning (the clipping problem)

`.content` is `overflow: auto`, so a list positioned absolutely inside it would be clipped
at the scroll container's edge. The list therefore renders in a **portal on
`document.body`** with `position: fixed`, placed from the trigger's
`getBoundingClientRect()`, and **flips above** the trigger when there is not enough room
below.

It closes on outside `pointerdown`, on `Escape`, and on `scroll`/`resize` — closing rather
than trying to follow the trigger, which keeps the positioning logic simple and avoids a
list detached from its control.

## Call sites (8 selects, 5 files)

- `wizard/RouteStep.tsx` — source connection, table/stream, destination connection
- `wizard/BehaviorStep.tsx` — cursor column
- `components/ScheduleFields.tsx` — custom interval unit
- `components/Pagination.tsx` — rows per page
- `components/RunFilters.tsx` — pipeline, status (uses `title` for status descriptions)

## Testing

`web/src/components/Select.test.tsx`:

- opens on trigger click and on `ArrowDown`
- `ArrowDown`/`ArrowUp` move the active option; `Home`/`End` jump
- `Enter` selects the active option and calls `onChange` with its value
- `Escape` closes without selecting and returns focus to the trigger
- typeahead jumps to the first option with a matching prefix
- outside `pointerdown` closes the list
- `aria-expanded` flips, and `aria-activedescendant` names the active option
- the placeholder renders when `value` is `''`

**Existing tests that drive selects will need rewriting** — `Pagination.test.tsx` uses
`getByRole('combobox')` with `fireEvent.change`, and `PipelineEditForm.test.tsx` selects a
cursor column the same way. This is the riskiest part of the change: those tests currently
pass by exercising native select semantics that no longer exist.

Browser pass: every one of the 8 dropdowns opens, selects, and closes correctly; a
dropdown near the bottom of the viewport flips above; a dropdown inside the scrolling
content area is not clipped; both themes.

## Out of scope

- Search/filtering, multi-select, option groups, virtualisation.
- A native-on-touch hybrid.
- Replacing radio groups, toggles, or any other control.
