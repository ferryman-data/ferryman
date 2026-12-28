import { useState } from 'react'
import type { ApiKeyCreated } from '../api/client'
import ConfirmDialog from './ConfirmDialog'
import Notice from './Notice'

// A new or rotated key, shown once: no Cancel, and Escape and the backdrop do nothing, since
// closing it loses the key. It is never put in a draft, the URL or storage.
export default function NewKeyDialog({
  created,
  dropped = 0,
  onDone,
}: {
  created: ApiKeyCreated
  // How many restricted connections a rotation took off the key's list.
  dropped?: number
  onDone: () => void
}) {
  // Said here, beside the button: a toast renders under the dialog's backdrop, and a screen reader
  // hears nothing outside a modal dialog.
  const [copied, setCopied] = useState<'yes' | 'failed' | null>(null)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(created.token)
      setCopied('yes')
    } catch {
      setCopied('failed')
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
        <button type="button" className="btn-ghost copy-btn" onClick={() => void copy()}>
          {copied === 'yes' ? 'Copied' : 'Copy'}
        </button>
      </div>
      <p
        role="status"
        className={copied === 'failed' ? 'copy-status error small' : 'copy-status muted small'}
      >
        {copied === 'yes' && 'Key copied to the clipboard.'}
        {copied === 'failed' && 'Could not copy. Select the key and copy it.'}
      </p>
      {dropped > 0 && (
        <Notice
          tone="warn"
          title={
            dropped === 1
              ? 'It no longer uses one restricted connection it was given'
              : `It no longer uses ${dropped} restricted connections it was given`
          }
        >
          You can't use {dropped === 1 ? 'it' : 'them'}, or {dropped === 1 ? 'it was' : 'they were'} deleted.
        </Notice>
      )}
      <span className="muted small">
        Send it as <code>Authorization: Bearer &lt;key&gt;</code>.
      </span>
    </ConfirmDialog>
  )
}
