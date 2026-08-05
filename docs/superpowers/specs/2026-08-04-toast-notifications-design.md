# Toast Notifications — Design

2026-08-04. Validated conversationally. Replaces inline *action-result* feedback with a
toast system; form and page-load errors deliberately stay inline.

## Goal

Transient action outcomes (run queued, schedule paused, connection tested) currently
render as inline text next to the button that triggered them. Move those to toasts so the
tables stay clean and the feedback is consistent across pages.

## Scope decision

Inline feedback in the SPA falls into three categories. Only the first moves:

| Category | Sites | Decision |
|---|---|---|
| Transient action results | `PipelineActions` (run/pause/resume), Connections **Test** outcome | **→ toasts** |
| Form submission errors | `ConnectionForm` save, `Wizard` create, `Login` | **stay inline** |
| Page-load failures | Pipelines/Connections list load, `ConnectionEdit` fetch | **stay inline** |

Form errors stay next to the form because a message that auto-dismisses while the user
is looking at a form they cannot submit is worse than the status quo — Login especially.
Page-load failures are not transient: the page has no data, so the message must persist.

## Architecture

### `web/src/toast/ToastContext.tsx` (new)

Mirrors the existing `auth/AuthContext.tsx` pattern. No new dependency.

```ts
type ToastKind = 'success' | 'error'
interface Toast { id: number; kind: ToastKind; message: string }
interface ToastApi { success: (message: string) => void; error: (message: string) => void }
export function useToast(): ToastApi        // throws outside a provider
export function ToastProvider({ children }: { children: ReactNode })
```

- `ToastProvider` holds `Toast[]`, assigns monotonically increasing ids, and renders
  `{children}<Toaster toasts={…} onDismiss={…} />` so mounting the provider is the only
  wiring needed.
- `success` schedules dismissal after **4000ms**; `error` never auto-dismisses.
- Pending timers are cleared on manual dismiss and on unmount.
- Mounted in `main.tsx` wrapping `<App/>`, inside `AuthProvider`.

### `web/src/components/Toaster.tsx` (new)

Presentational only — takes `toasts` and `onDismiss` as props (no context use), so it can
be tested in isolation.

- Fixed bottom-right stack, `flex-direction: column-reverse` so the newest sits nearest
  the corner and the stack grows upward. 8px gaps, `max-width: 360px`, text wraps.
- Each toast: flat `--surface-2`, hairline `--border`, `--r` radius, `--shadow`, a status
  dot coloured `--ok` / `--danger` (reusing the app's established dot language rather than
  a new colour treatment), the message, and a `×` dismiss button.
- `role="status"` for success, `role="alert"` for errors; dismiss button has
  `aria-label="Dismiss"`.
- Short fade/slide-in; the existing global `prefers-reduced-motion` rule disables it.
- No stack cap and no de-duplication (YAGNI — the stack is self-limiting in practice).

## Call-site changes

### `components/PipelineActions.tsx`

Drops the `Result` type, the `result` state, and the inline `<span>`. `act()` takes the
success message and calls `toast.success(...)`; the catch calls `toast.error(...)`.
`busy` state and button disabling are unchanged.

### `pages/Connections.tsx`

The `testing…` pending indicator **stays inline** — it is a progress state bound to the
row, not a notification. The ✓/✕ outcome moves to a toast, so `tests` state narrows from
`'running' | TestResult` to just a set of in-flight ids.

### Message content

A toast is detached from the row that triggered it, so every message names its subject:

- `Demo: run queued`
- `Demo: schedule paused` / `Demo: schedule resumed`
- `localhost: connected`
- Errors: `<name>: <server detail>`, e.g. `Demo: A run is already in progress`

## Testing

- `toast/ToastContext.test.tsx`: `success` adds a toast; it auto-dismisses after 4s
  (vitest fake timers); `error` persists past that window; manual dismiss removes one
  toast without touching others.
- `components/PipelineActions.test.tsx`: rewritten — its three current assertions check
  inline text. Tests render inside a `ToastProvider` and assert the toast content
  (including the 409 server message) instead.
- Browser pass: trigger a run, pause/resume, and test a connection in both themes;
  confirm success toasts vanish on their own and an error toast stays until dismissed.

## Out of scope

- Form errors, Login, page-load failures (stay inline, per the table above).
- Toasts from non-React code (e.g. a global 401 handler in `client.ts`).
- Adding feedback where there is none today — notably connection **delete**, which
  currently reloads silently.
- Stack caps, de-duplication, undo actions, per-toast titles/icons beyond the status dot.
