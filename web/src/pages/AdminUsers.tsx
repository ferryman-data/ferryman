import { useEffect, useState } from 'react'
import { api, type User } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useToast } from '../toast/ToastContext'
import Select from '../components/Select'
import ConfirmDialog from '../components/ConfirmDialog'
import { loadFailed } from '../lib/errors'
import { listStatus } from '../lib/listState'

const ROLES = [
  { value: 'ADMIN', label: 'ADMIN' },
  { value: 'MEMBER', label: 'MEMBER' },
]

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

  const load = () => {
    api
      .listUsers()
      .then(setUsers)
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

  const resetPassword = (u: User) => {
    const pw = window.prompt(`New password for ${u.email}`)
    if (!pw) return
    void act(() => api.updateUser(u.id, { password: pw }), `${u.email}: password reset`)
  }

  const remove = (u: User) => {
    setPendingDelete(null)
    void act(() => api.deleteUser(u.id), `${u.email} deleted`)
  }

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h2>Users</h2>
          <span className="subtitle">
            Admins can manage users and roles. Members use the app but cannot see this page.
          </span>
        </div>
        {!creating && <button onClick={() => setCreating(true)}>+ New user</button>}
      </div>

      {error && <p className="error">{error}</p>}

      {creating && (
        <div className="card form">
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
            <button
              type="button"
              disabled={busy || !email.trim() || password.length < MIN_PASSWORD}
              onClick={() => void create()}
            >
              Create user
            </button>
            <button type="button" className="link" onClick={() => setCreating(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}

      <table className="grid">
        <thead>
          <tr>
            <th>Email</th>
            <th>Role</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {(users ?? []).map((u) => {
            const isSelf = u.id === me?.id
            return (
              <tr key={u.id}>
                <td>
                  {u.email}
                  {isSelf && <span className="muted small"> · you</span>}
                </td>
                <td>
                  {isSelf ? (
                    // The server refuses self-role changes; don't offer the control.
                    <span className="tag">{u.role}</span>
                  ) : (
                    <Select
                      ariaLabel={`Role for ${u.email}`}
                      value={u.role}
                      options={ROLES}
                      onChange={(v) =>
                        void act(() => api.updateUser(u.id, { role: v }), `${u.email}: now ${v}`)
                      }
                    />
                  )}
                </td>
                <td>
                  <div className="row-actions">
                    <button className="btn-ghost" disabled={busy} onClick={() => resetPassword(u)}>
                      Reset password
                    </button>
                    {!isSelf && (
                      <button
                        className="danger-link"
                        disabled={busy}
                        onClick={() => setPendingDelete(u)}
                      >
                        Delete
                      </button>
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
