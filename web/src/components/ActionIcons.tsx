// Row and page action icons shared by more than one screen: inline SVG at the button's icon size,
// stroke 1.5 from .btn-icon svg. Each pairs with its act-* hover class (web/CLAUDE.md).

// A circle-with-slash for disable or turn off; a power symbol to bring it back.
export const DisableIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <circle cx="12" cy="12" r="8.5" />
    <path d="M6 6 18 18" />
  </svg>
)

export const EnableIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M12 3.5v8" />
    <path d="M17.5 6.8a8 8 0 1 1-11 0" />
  </svg>
)

// Two bars to pause what runs by itself; a triangle to let it run again.
export const PauseIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M9.5 7.5v9M14.5 7.5v9" />
  </svg>
)

export const ResumeIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M8.5 6.5 17.5 12l-9 5.5z" fill="currentColor" stroke="none" />
  </svg>
)

// Run now is a circled triangle, so it stays distinct from the bare triangle that resumes a
// schedule: a paused pipeline or job shows both.
export const RunIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <circle cx="12" cy="12" r="9" />
    <path d="M10 8.5 16 12l-6 3.5z" fill="currentColor" stroke="none" />
  </svg>
)

// A pencil: change something in place.
export const EditIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M4 20h4L18.5 9.5a2.1 2.1 0 0 0-3-3L5 17v3z" />
    <path d="M14.5 5.5 18.5 9.5" />
  </svg>
)

// One arrow round: read a list again. Only for that: an action that changes something (a
// restart, a key's rotation) has a glyph of its own below.
export const RefreshIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3" />
    <path d="M4.5 4.5v4h4" />
  </svg>
)

// Back to the start: a pipeline restarted from an earlier point. Not the refresh arrow, which
// changes nothing.
export const RestartIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M19 19 9 12l10-7v14Z" />
    <path d="M5 19V5" />
  </svg>
)

// Two arrows round: a key's secret replaced by a new one.
export const RotateIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8" />
    <path d="M21 3v5h-5" />
    <path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16" />
    <path d="M8 16H3v5" />
  </svg>
)

// A padlock, as Change password has in the account menu (Layout's PASSWORD_ICON): a password
// reset. Never a key, which is the API keys page.
export const LockIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M8 11V8a4 4 0 1 1 8 0v3M5.5 11h13v9.5h-13zM12 15v2" />
  </svg>
)

// A cross: close or dismiss what it sits on (a toast).
export const CloseIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M6 6 18 18" />
    <path d="M18 6 6 18" />
  </svg>
)

// A check: it passed (the wizard's pre-flight).
export const CheckIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="m5 12.5 4.5 4.5L19 7.5" />
  </svg>
)

// The mark on a chosen preset chip (.chip-presets .preset.on), beside its color: never color alone.
export const ChosenMark = () => (
  <svg viewBox="0 0 16 16" aria-hidden="true">
    <path d="m3.5 8.5 3 3 6-7" />
  </svg>
)

// A plus: make a new one (the create button that ends a list card's toolbar).
export const PlusIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M12 5v14M5 12h14" />
  </svg>
)

// A search glass, inside a filter's box at its start (.search-box: the name filters, the Catalog's).
export const SearchIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M4 11a7 7 0 1 0 14 0 7 7 0 1 0-14 0M20 20l-3.5-3.5" />
  </svg>
)

// What a card on a diagram is (.flow-icon): a pipeline, something carried to the place it
// lands (the menu's Pipelines glyph, Layout's NAV), or a SQL step, a statement at its prompt.
export const PipelineIcon = () => (
  <svg className="connector-icon" viewBox="0 0 24 24" aria-hidden="true">
    <path d="M2.5 12h10M9 8l4 4-4 4M15.5 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0" />
  </svg>
)

export const SqlIcon = () => (
  <svg className="connector-icon" viewBox="0 0 24 24" aria-hidden="true">
    <path d="m5 8 4 4-4 4M12 16.5h7" />
  </svg>
)
