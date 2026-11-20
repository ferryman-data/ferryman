import { useState } from 'react'
import { api } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { PASSWORD_RULE, newPasswordProblem, newPasswordReady, passwordMismatch } from '../lib/password'
import ConfirmDialog from './ConfirmDialog'

interface Props {
  onClose: () => void
}

// The signed-in user's own password, asked for the current one; a refusal (a wrong current
// password, too many tries) stays in the dialog with what was typed. A change ends every
// session, this one included, so success goes to the sign-in page with the reason.
export default function ChangePasswordDialog({ onClose }: Props) {
  const { passwordChanged } = useAuth()
  const [current, setCurrent] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      await api.changeOwnPassword(current, password)
      passwordChanged()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not change the password')
      setBusy(false)
    }
  }

  return (
    <ConfirmDialog
      title="Change password"
      body="You'll be signed out everywhere, here included, and sign in again with the new password."
      confirmLabel="Change password"
      danger={false}
      asForm
      busy={busy}
      canConfirm={current !== '' && newPasswordReady(password, confirm)}
      why={current === '' ? 'Enter your current password.' : newPasswordProblem(password, confirm)}
      error={error}
      onConfirm={() => void save()}
      onCancel={onClose}
    >
      <label className="modal-typed">
        <span>
          Current password<span aria-hidden="true"> *</span>
        </span>
        <input
          type="password"
          autoComplete="current-password"
          value={current}
          onChange={(e) => setCurrent(e.target.value)}
          required
        />
      </label>
      <label className="modal-typed">
        <span>
          New password<span aria-hidden="true"> *</span>
        </span>
        <input
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required
        />
      </label>
      <p className="muted small">{PASSWORD_RULE}</p>
      <label className="modal-typed">
        <span>
          Confirm new password<span aria-hidden="true"> *</span>
        </span>
        <input
          type="password"
          autoComplete="new-password"
          value={confirm}
          onChange={(e) => setConfirm(e.target.value)}
          required
        />
      </label>
      {passwordMismatch(password, confirm) && (
        <p className="muted small">{passwordMismatch(password, confirm)}</p>
      )}
    </ConfirmDialog>
  )
}
