import { useEffect, useRef, useState, type ReactNode } from 'react'

interface Props {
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
  onConfirm: () => void
  onCancel: () => void
}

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
  onConfirm,
  onCancel,
}: Props) {
  const [typed, setTyped] = useState('')
  const dialogRef = useRef<HTMLDivElement>(null)
  // Callers pass onCancel inline, a new function every render. Depending on it re-ran the
  // effect below on each parent render, and its cleanup threw focus back to the opener
  // behind the modal; read it through a ref so the trap is set up once.
  const onCancelRef = useRef(onCancel)
  useEffect(() => {
    onCancelRef.current = onCancel
  })

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null
    dialogRef.current?.focus()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onCancelRef.current()
      if (e.key !== 'Tab') return
      // The dialog is modal, so Tab must not reach the page behind it.
      const focusable = dialogRef.current?.querySelectorAll<HTMLElement>(
        'button:not([disabled]), input, [tabindex]:not([tabindex="-1"])',
      )
      if (!focusable || focusable.length === 0) return
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault()
        first.focus()
      } else if (e.shiftKey && document.activeElement === first) {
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

  const satisfied = requireTyped === undefined || typed === requireTyped

  return (
    <div className="modal-backdrop" data-testid="modal-backdrop" onClick={onCancel}>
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
        {children}
        {requireTyped !== undefined && (
          <label className="modal-typed">
            <span>
              Type <code>{requireTyped}</code> to confirm
            </span>
            <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
          </label>
        )}
        {error && <p className="error modal-error">{error}</p>}
        <div className="modal-actions">
          <button type="button" className="btn-ghost" onClick={onCancel}>
            Cancel
          </button>
          <button
            type="button"
            className={danger ? 'btn-danger' : ''}
            disabled={busy || !satisfied || !canConfirm}
            onClick={onConfirm}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  )
}
