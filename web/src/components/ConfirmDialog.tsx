import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { useLeave } from '../lib/useLeave'

interface BaseProps {
  title: string
  body?: ReactNode
  children?: ReactNode
  confirmLabel?: string
  danger?: boolean
  requireTyped?: string
  error?: string | null
  busy?: boolean
  // False keeps the confirm button disabled, for dialogs whose children collect input.
  canConfirm?: boolean
  // Why the confirm button can't be pressed yet, said on a line under the buttons as every form
  // says it: a disabled button never goes unexplained.
  why?: string | null
  // False: no Cancel, and Escape and the backdrop do nothing, for a dialog whose content is
  // lost when it closes (a new API key, shown once).
  dismissible?: boolean
  // True: the content is a form, so Enter in a field confirms, as on the app's other forms.
  asForm?: boolean
  onCancel: () => void
}

// An info dialog only shows something (a key's details): one Close button, which Escape and the
// backdrop also mean, and nothing to confirm.
type Props = BaseProps & ({ info: true; onConfirm?: never } | { info?: false; onConfirm: () => void })

export default function ConfirmDialog({
  title,
  body,
  children,
  confirmLabel = 'Delete',
  danger = true,
  requireTyped,
  error,
  busy = false,
  canConfirm = true,
  why,
  dismissible = true,
  asForm = false,
  info = false,
  onConfirm,
  onCancel,
}: Props) {
  const [typed, setTyped] = useState('')
  const dialogRef = useRef<HTMLDivElement>(null)
  // Closed, it is gone at once; a picture of it fades away (lib/useLeave).
  const backdropRef = useRef<HTMLDivElement>(null)
  useLeave(true, backdropRef)
  // Callers pass onCancel inline, a new function every render. Depending on it re-ran the
  // effect below on each parent render, and its cleanup threw focus back to the opener
  // behind the modal; read it through a ref so the trap is set up once.
  const onCancelRef = useRef(onCancel)
  // Nothing may dismiss the dialog while its request is in flight: a failure would be set on a
  // dialog that is already gone. Read through a ref for the same reason as onCancel.
  const lockedRef = useRef(busy || !dismissible)
  const dismiss = () => {
    if (!lockedRef.current) onCancelRef.current()
  }
  useEffect(() => {
    onCancelRef.current = onCancel
    lockedRef.current = busy || !dismissible
  })
  // Where the pointer went down: a drag that starts in the dialog and ends on the backdrop
  // clicks the backdrop, and must not close the dialog and discard what was typed.
  const pressedInside = useRef(false)

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null
    dialogRef.current?.focus()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (!lockedRef.current) onCancelRef.current()
        return
      }
      if (e.key !== 'Tab') return
      // The dialog is modal, so Tab must not reach the page behind it.
      const focusable = dialogRef.current?.querySelectorAll<HTMLElement>(
        'button:not([disabled]), input:not([disabled]), select:not([disabled]), ' +
          'textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])',
      )
      if (!focusable || focusable.length === 0) return
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      // Focus starts on the dialog container, which is neither first nor last, so it counts
      // as "before the first": Shift+Tab from it must wrap to the end, not leave the modal.
      const atStart = document.activeElement === first || document.activeElement === dialogRef.current
      if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault()
        first.focus()
      } else if (e.shiftKey && atStart) {
        e.preventDefault()
        last.focus()
      }
    }
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('keydown', onKey)
      opener?.focus?.()
    }
  }, [])

  // A refusal comes into view: in a dialog taller than the window the actions stay pinned at
  // the bottom while the content scrolls, so pressing one from the top of the dialog left the
  // reason, which sits at the end of the content, off screen. Absent under jsdom.
  const errorRef = useRef<HTMLParagraphElement>(null)
  useEffect(() => {
    if (error) errorRef.current?.scrollIntoView?.({ block: 'nearest' })
  }, [error])

  const satisfied = requireTyped === undefined || typed === requireTyped
  const enabled = !busy && satisfied && canConfirm
  const whyId = useId()
  // Only while it is the reason: not once the dialog may confirm, and not over a request in flight.
  const reason = !canConfirm && !busy ? why : null

  const content = (
    <>
      {children}
      {requireTyped !== undefined && (
        <label className="modal-typed">
          <span>
            Type <code>{requireTyped}</code> to confirm
          </span>
          <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
        </label>
      )}
      {/* An alert, so a screen reader hears a refusal as it would a toast's. */}
      {error && (
        <p className="error modal-error" role="alert" ref={errorRef}>
          {error}
        </p>
      )}
      <div className="modal-actions">
        {info ? (
          <button type="button" onClick={onCancel}>
            Close
          </button>
        ) : (
          <>
            {dismissible && (
              <button type="button" className="btn-ghost" disabled={busy} onClick={onCancel}>
                Cancel
              </button>
            )}
            <button
              type={asForm ? 'submit' : 'button'}
              className={danger ? 'btn-danger' : ''}
              disabled={!enabled}
              aria-describedby={reason ? whyId : undefined}
              onClick={asForm ? undefined : onConfirm}
            >
              {confirmLabel}
            </button>
          </>
        )}
        {reason && (
          <p id={whyId} className="muted small modal-why">
            {reason}
          </p>
        )}
      </div>
    </>
  )

  // Rendered at <body>, so a dialog opened from inside a styled container (the page head, a
  // table cell) doesn't take that container's button and text styles.
  return createPortal(
    <div
      ref={backdropRef}
      className="modal-backdrop"
      data-testid="modal-backdrop"
      onMouseDown={(e) => {
        pressedInside.current = e.target !== e.currentTarget
      }}
      onClick={() => {
        if (pressedInside.current) {
          pressedInside.current = false
          return
        }
        dismiss()
      }}
    >
      <div
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        tabIndex={-1}
        ref={dialogRef}
        onClick={(e) => e.stopPropagation()}
      >
        <h2 className="modal-title">{title}</h2>
        {body && <div className="modal-body">{body}</div>}
        {asForm ? (
          <form
            noValidate
            onSubmit={(e) => {
              e.preventDefault()
              if (enabled) onConfirm?.()
            }}
          >
            {content}
          </form>
        ) : (
          content
        )}
      </div>
    </div>,
    document.body,
  )
}
