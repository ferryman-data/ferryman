import { useEffect, useState } from 'react'
import { api, type User } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useToast } from '../toast/ToastContext'
import Select from '../components/Select'
import ConfirmDialog from '../components/ConfirmDialog'
import DeleteButton from '../components/DeleteButton'
import { loadFailed } from '../lib/errors'
import { listStatus } from '../lib/listState'

const ROLES = [
  { value: 'ADMIN', label: 'Admin' },
  { value: 'MEMBER', label: 'Member' },
]
const roleLabel = (role: string) => ROLES.find((r) => r.value === role)?.label ?? role

// Mirrors NewPassword in engine/src/dataroute/api/schemas.py.
const MIN_PASSWORD = 8

export default function AdminUsers() {
  const { user: me } = useAuth()
  const toast = useToast()
  const [users, setUsers] = useState<User[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [role, setRole] = useState('MEMBER')
  const [busy, setBusy] = useState(false)
  const [pendingDelete, setPendingDelete] = useState<User | null>(null)
  const [resetting, setResetting] = useState<User | null>(null)
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [resetError, setResetError] = useState<string | null>(null)

  const load = () => {
    api
      .listUsers()
      .then((u) => {
        setUsers(u)
        setError(null)
      })
      .catch((e) => setError(loadFailed('users', e)))
  }
  useEffect(load, [])

  const act = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true)
    try {
      await fn()
      toast.success(done)
      load()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : 'Action failed')
    } finally {
      setBusy(false)
    }
  }

  const create = () =>
    act(async () => {
      await api.createUser({ email, password, role })
      setEmail('')
      setPassword('')
      setRole('MEMBER')
      setCreating(false)
    }, `${email} created`)

  const openReset = (u: User) => {
    setResetting(u)
    setNewPassword('')
    setConfirmPassword('')
    setResetError(null)
  }

  const resetPassword = async (u: User) => {
    setBusy(true)
    setResetError(null)
    try {
      await api.updateUser(u.id, { password: newPassword })
      toast.success(`${u.email}: password reset`)
      setResetting(null)
    } catch (e) {
      setResetError(e instanceof Error ? e.message : 'Reset failed')
    } finally {
      setBusy(false)
    }
  }
  const mismatch = confirmPassword !== '' && confirmPassword !== newPassword

  const remove = (u: User) => {
    setPendingDelete(null)
    void act(() => api.deleteUser(u.id), `${u.email} deleted`)
  }

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Users</h1>
          <span className="subtitle">
            Admins can manage users and roles. Members use the app but cannot see this page.
          </span>
        </div>
        {!creating && <button onClick={() => setCreating(true)}>+ New user</button>}
      </div>

      {error && <p className="error">{error}</p>}

      {creating && (
        <form
          className="card form"
          noValidate
          onSubmit={(e) => {
            e.preventDefault()
            if (!busy && email.trim() && password.length >= MIN_PASSWORD) void create()
          }}
        >
          <label>
            Email
            <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
          </label>
          <label>
            Initial password
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              minLength={MIN_PASSWORD}
              required
            />
          </label>
          <span className="muted small">At least {MIN_PASSWORD} characters.</span>
          <label>
            Role
            <Select ariaLabel="Role" value={role} options={ROLES} onChange={setRole} />
          </label>
          <div className="actions">
            <button type="submit" disabled={busy || !email.trim() || password.length < MIN_PASSWORD}>
              Create user
            </button>
            <button type="button" className="link" onClick={() => setCreating(false)}>
              Cancel
            </button>
          </div>
        </form>
      )}

      <div className="table-scroll">
        <table className="grid">
          <thead>
            <tr>
              <th className="grow">Email</th>
              <th>Role</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {(users ?? []).map((u) => {
              const isSelf = u.id === me?.id
              return (
                <tr key={u.id}>
                  <td className="grow">
                    {u.email}
                    {isSelf && <span className="muted small"> · you</span>}
                  </td>
                  <td>
                    {isSelf ? (
                      // The server refuses self-role changes; don't offer the control.
                      <span className="tag">{roleLabel(u.role)}</span>
                    ) : (
                      <Select
                        ariaLabel={`Role for ${u.email}`}
                        value={u.role}
                        options={ROLES}
                        onChange={(v) =>
                          void act(() => api.updateUser(u.id, { role: v }), `${u.email}: now ${roleLabel(v)}`)
                        }
                      />
                    )}
                  </td>
                  <td>
                    <div className="row-actions">
                      <button className="btn-ghost" disabled={busy} onClick={() => openReset(u)}>
                        Reset password
                      </button>
                      {!isSelf && (
                        <DeleteButton
                          label={`Delete ${u.email}`}
                          title="Delete user"
                          disabled={busy}
                          onClick={() => setPendingDelete(u)}
                        />
                      )}
                    </div>
                  </td>
                </tr>
              )
            })}
            {listStatus(users, error) === 'loading' && (
              <tr>
                <td colSpan={3} className="muted">
                  Loading…
                </td>
              </tr>
            )}
            {listStatus(users, error) === 'empty' && (
              <tr>
                <td colSpan={3} className="empty">
                  <span className="empty-t">No users</span>
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {resetting && (
        <ConfirmDialog
          title="Reset password"
          body={
            <>
              <strong>{resetting.email}</strong> will be signed out everywhere and must use the
              new password.
            </>
          }
          confirmLabel="Reset password"
          danger={false}
          busy={busy}
          canConfirm={newPassword.length >= MIN_PASSWORD && newPassword === confirmPassword}
          error={resetError}
          onConfirm={() => void resetPassword(resetting)}
          onCancel={() => setResetting(null)}
        >
          <label className="modal-typed">
            <span>New password</span>
            <input
              type="password"
              autoComplete="new-password"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
            />
          </label>
          <label className="modal-typed">
            <span>Confirm new password</span>
            <input
              type="password"
              autoComplete="new-password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
            />
          </label>
          <p className="muted small">
            {mismatch ? "The passwords don't match." : `At least ${MIN_PASSWORD} characters.`}
          </p>
        </ConfirmDialog>
      )}
      {pendingDelete && (
        <ConfirmDialog
          title="Delete user"
          body={
            <>
              <strong>{pendingDelete.email}</strong> will lose access immediately.
            </>
          }
          busy={busy}
          onConfirm={() => remove(pendingDelete)}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  )
}
