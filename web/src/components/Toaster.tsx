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

export default function Toaster({ toasts, onDismiss }: Props) {
  if (toasts.length === 0) return null
  return (
    <div className="toasts">
      {toasts.map((t) => (
        <div
          key={t.id}
          className={t.kind === 'error' ? 'toast err' : 'toast ok'}
          role={t.kind === 'error' ? 'alert' : 'status'}
        >
          <span className="msg">{t.message}</span>
          <button type="button" className="x" aria-label="Dismiss" onClick={() => onDismiss(t.id)}>
            <CloseIcon />
          </button>
        </div>
      ))}
    </div>
  )
}
