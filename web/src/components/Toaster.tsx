import { useState } from 'react'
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
}

// How many toasts show an edge behind the newest while they are stacked; older ones are there,
// counted on the button, and out of sight.
const EDGES = 2

// Toasts in the corner of the window. Several are a stack: the newest in front, whole, and the
// ones before it behind, each showing an edge above it, so there are visibly more than one and
// they cover one toast's worth of the page, not a column of it. The button over the stack opens
// it into the column, newest on top, and closes it again.
export default function Toaster({ toasts, onDismiss }: Props) {
  const [opened, setOpened] = useState(false)
  const several = toasts.length > 1
  // Open only while there is a stack to open: once it is down to one toast, the next stack
  // starts closed (state adjusted as it renders).
  if (!several && opened) setOpened(false)
  if (toasts.length === 0) return null
  const expanded = several && opened
  const newest = toasts.length - 1
  return (
    <div className={several && !expanded ? 'toasts stacked' : 'toasts'}>
      <div className="toast-stack">
        {toasts.map((t, i) => {
          const behind = several && !expanded && i !== newest
          return (
            <div
              key={t.id}
              className={t.kind === 'error' ? 'toast err' : 'toast ok'}
              role={t.kind === 'error' ? 'alert' : 'status'}
              data-depth={behind ? Math.min(newest - i, EDGES + 1) : undefined}
              // Behind the newest it shows an edge and no more: its text was said when it
              // arrived, and its button is not one to reach by Tab.
              inert={behind}
            >
              <span className="msg">{t.message}</span>
              <button type="button" className="x" aria-label="Dismiss" onClick={() => onDismiss(t.id)}>
                <CloseIcon />
              </button>
            </div>
          )
        })}
      </div>
      {several && (
        <button
          type="button"
          className="toasts-toggle"
          aria-expanded={expanded}
          onClick={() => setOpened(!expanded)}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d={expanded ? 'M6 9.5 12 15.5 18 9.5' : 'M6 14.5 12 8.5 18 14.5'} />
          </svg>
          {expanded ? 'Stack notifications' : `Show all ${toasts.length} notifications`}
        </button>
      )}
    </div>
  )
}
