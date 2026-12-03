import { useState } from 'react'
import { leavingLifted } from '../lib/useLeave'
import { CloseIcon } from './ActionIcons'

export type ToastKind = 'success' | 'error'

export interface Toast {
  id: number
  kind: ToastKind
  message: string
}

interface Props {
  toasts: Toast[]
  onDismiss: (id: number) => void
  // A toast's Dismiss button took the focus (true) or gave it up (false): its timer waits.
  onHold?: (id: number, holding: boolean) => void
}

// How many toasts show an edge behind the newest while they are stacked; older ones are there,
// counted on the button, and out of sight.
const EDGES = 2

// Toasts in the corner of the window. Several are a stack: the newest in front, whole, and the
// ones before it behind, each showing an edge above it, so there are visibly more than one and
// they cover one toast's worth of the page, not a column of it. The button over the stack opens
// it into a column, newest on top, which scrolls when it is taller than the window, and closes
// it again.
//
// A toast behind the newest keeps its role and its text for assistive tech: two raised together
// put the first one behind from its first render, and it must still be announced. Only its
// Dismiss button is out of reach, since it can't be seen.
export default function Toaster({ toasts, onDismiss, onHold }: Props) {
  const [opened, setOpened] = useState(false)
  // The toast whose Dismiss button has the focus. If a newer toast arrives while it does, the
  // stack shows open until the focus leaves: closing over it would put a focused button out of
  // sight and out of reach, and drop the keyboard out of the toasts.
  const [focused, setFocused] = useState<number | null>(null)
  // Once the stack has opened over a focused button it stays open while the focus is anywhere
  // in the toasts: moving it to "Stack notifications" must not close the stack, and move that
  // button, before the press lands on it.
  const [held, setHeld] = useState(false)
  const several = toasts.length > 1
  // Open only while there is a stack to open: once it is down to one toast, the next stack
  // starts closed (state adjusted as it renders).
  if (!several && opened) setOpened(false)
  const newest = toasts.at(-1)?.id
  const focusBehind = focused !== null && focused !== newest && toasts.some((t) => t.id === focused)
  if (focusBehind && !held) setHeld(true)
  if (!several && held) setHeld(false)
  const expanded = several && (opened || held || focusBehind)
  // Newest first, in the page and to the keyboard as on screen.
  const newestFirst = [...toasts].reverse()
  if (toasts.length === 0) return null
  return (
    <div
      className={several && !expanded ? 'toasts stacked' : 'toasts'}
      // The focus has left the toasts altogether, not moved between their buttons.
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) setHeld(false)
      }}
    >
      {several && (
        <button
          type="button"
          className="toasts-toggle"
          aria-expanded={expanded}
          onClick={() => {
            setOpened(!expanded)
            setHeld(false)
          }}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d={expanded ? 'M6 9.5 12 15.5 18 9.5' : 'M6 14.5 12 8.5 18 14.5'} />
          </svg>
          {expanded ? 'Stack notifications' : `Show all ${toasts.length} notifications`}
        </button>
      )}
      <div className="toast-stack">
        {newestFirst.map((t, depth) => {
          const behind = several && !expanded && depth > 0
          return (
            <div
              key={t.id}
              className={t.kind === 'error' ? 'toast err' : 'toast ok'}
              role={t.kind === 'error' ? 'alert' : 'status'}
              data-depth={behind ? Math.min(depth, EDGES + 1) : undefined}
              // One in sight sinks away as it goes (lib/useLeave); one behind the newest just goes.
              ref={behind ? undefined : leavingLifted}
            >
              <span className="toast-icon">{t.kind === 'error' ? <FailedIcon /> : <DoneIcon />}</span>
              <span className="msg">{t.message}</span>
              <button
                type="button"
                className="x"
                aria-label="Dismiss"
                inert={behind}
                onFocus={() => {
                  setFocused(t.id)
                  onHold?.(t.id, true)
                }}
                onBlur={() => {
                  setFocused((id) => (id === t.id ? null : id))
                  onHold?.(t.id, false)
                }}
                onClick={() => onDismiss(t.id)}
              >
                <CloseIcon />
              </button>
            </div>
          )
        })}
      </div>
    </div>
  )
}

// What happened, beside the words that say it: a check in a ring, or a mark in one.
const DoneIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M8 12.5l3 3 5-6" />
  </svg>
)

const FailedIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M12 7.5v5.5M12 16.5v.01" />
  </svg>
)
