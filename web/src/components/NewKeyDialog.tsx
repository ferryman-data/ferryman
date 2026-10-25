import type { ApiKeyCreated } from '../api/client'
import { useToast } from '../toast/ToastContext'
import ConfirmDialog from './ConfirmDialog'

// A new or rotated key, shown once: no Cancel, and Escape and the backdrop do nothing, since
// closing it loses the key. It is never put in a draft, the URL or storage.
export default function NewKeyDialog({ created, onDone }: { created: ApiKeyCreated; onDone: () => void }) {
  const toast = useToast()
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(created.token)
      toast.success('Key copied')
    } catch {
      toast.error('Could not copy; select the key and copy it')
    }
  }
  return (
    <ConfirmDialog
      title="Copy your new API key"
      body={
        <>
          This is the only time the key for <strong>{created.name}</strong> is shown. Store it in your CI's
          secret store; it can't be shown again.
        </>
      }
      confirmLabel="Done"
      danger={false}
      dismissible={false}
      onConfirm={onDone}
      onCancel={onDone}
    >
      <div className="token-row">
        <input
          className="mono"
          readOnly
          aria-label="New API key"
          value={created.token}
          onFocus={(e) => e.target.select()}
        />
        <button type="button" className="btn-ghost" onClick={() => void copy()}>
          Copy
        </button>
      </div>
      <span className="muted small">
        Send it as <code>Authorization: Bearer &lt;key&gt;</code>.
      </span>
    </ConfirmDialog>
  )
}
