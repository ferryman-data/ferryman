import { LockIcon, PlusIcon } from '../components/ActionIcons'
import { useCallback, useEffect, useState } from 'react'
import { api, type Role, type UserRow } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useCan } from '../auth/permissions'
import { canGrant } from '../lib/roles'
import { useToast } from '../toast/ToastContext'
import Select from '../components/Select'
import ConfirmDialog from '../components/ConfirmDialog'
import DeleteButton from '../components/DeleteButton'
import KeysMadeBy from '../components/KeysMadeBy'
import Tooltip, { FullText } from '../components/Tooltip'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { useLatestRequest } from '../lib/latest'
import { listStatus } from '../lib/listState'
import { PASSWORD_RULE, newPasswordProblem, newPasswordReady, passwordMismatch } from '../lib/password'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import NameFilter from '../components/NameFilter'
import { useListParams } from '../lib/listParams'
import { SkeletonRows } from '../components/Skeleton'
import RefreshButton from '../components/RefreshButton'
import ListFoot from '../components/ListFoot'
import TableScroll from '../components/TableScroll'

export default function AdminUsers() {
  const { user: me } = useAuth()
  const can = useCan()
  const toast = useToast()
  const [roles, setRoles] = useState<Role[]>([])
  const [users, setUsers] = useState<UserRow[] | null>(null)
  const [error, setErrorFor, errors] = useErrorSlots()
  const url = useListParams()
  const emailFilter = url.get('email')
  const [creating, setCreating] = useState(false)
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [passwordConfirm, setPasswordConfirm] = useState('')
  const [role, setRole] = useState('MEMBER')
  const [createError, setCreateError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [pendingDelete, setPendingDelete] = useState<UserRow | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [resetting, setResetting] = useState<UserRow | null>(null)
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [resetError, setResetError] = useState<string | null>(null)
  const [roleChange, setRoleChange] = useState<{ user: UserRow; to: string } | null>(null)
  const [roleError, setRoleError] = useState<string | null>(null)

  const beginRequest = useLatestRequest()
  const load = useCallback(() => {
    const isCurrent = beginRequest()
    return api
      .listUsers()
      .then((u) => {
        if (!isCurrent()) return
        setUsers(u)
        setErrorFor('users', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('users', loadFailed('users', e))
      })
  }, [beginRequest, setErrorFor])
  useEffect(() => {
    void load()
  }, [load])

  const mine = me?.permissions ?? []
  const canViewRoles = can('roles:view')
  useEffect(() => {
    if (canViewRoles)
      api
        .listRoles()
        .then(setRoles)
        .catch((e) => setErrorFor('roles', loadFailed('roles', e)))
  }, [canViewRoles, setErrorFor])

  // Nobody hands out more than they hold, and nobody acts on a user whose role allows more than
  // theirs; the server enforces both, this only decides what is worth offering.
  const roleOptions = roles.map((r) => {
    const grantable = canGrant(r, mine)
    return {
      value: r.id,
      label: r.name,
      disabled: !grantable,
      note: grantable ? undefined : 'allows more than yours',
    }
  })
  const outranks = (u: UserRow) => {
    const theirs = roles.find((r) => r.id === u.role)
    return theirs !== undefined && !canGrant(theirs, mine)
  }
  const defaultRole =
    roleOptions.find((o) => o.value === 'MEMBER' && !o.disabled)?.value ??
    roleOptions.find((o) => !o.disabled)?.value ??
    'MEMBER'

  const roleName = (id: string) => roles.find((r) => r.id === id)?.name ?? id
  // What the change gives and takes, counted from the two roles' permissions; nothing is said
  // when either role isn't among those listed.
  const roleDifference = (from: string, to: string): string | null => {
    const before = roles.find((r) => r.id === from)?.permissions
    const after = roles.find((r) => r.id === to)?.permissions
    if (!before || !after) return null
    const count = (n: number) => (n === 1 ? '1 permission' : `${n.toLocaleString('en-US')} permissions`)
    const gained = after.filter((p) => !before.includes(p)).length
    const lost = before.filter((p) => !after.includes(p)).length
    if (gained === 0 && lost === 0) return 'The two roles allow the same things.'
    if (lost === 0) return `They gain ${count(gained)} and lose none.`
    if (gained === 0) return `They lose ${count(lost)} and gain none.`
    return `They gain ${count(gained)} and lose ${count(lost)}.`
  }

  // A refusal stays in the dialog, with the choice that was made.
  const changeRole = async ({ user, to }: { user: UserRow; to: string }) => {
    setBusy(true)
    setRoleError(null)
    try {
      await api.setUserRole(user.id, to)
      toast.success(`${user.email}: now ${roleName(to)}`)
      setRoleChange(null)
      load()
    } catch (e) {
      setRoleError(e instanceof Error ? e.message : 'Could not change the role')
    } finally {
      setBusy(false)
    }
  }

  const openCreate = () => {
    setEmail('')
    setPassword('')
    setPasswordConfirm('')
    setRole(defaultRole)
    setCreateError(null)
    setCreating(true)
  }

  // A failure (a taken email) stays in the dialog with what was typed.
  const create = async () => {
    setBusy(true)
    setCreateError(null)
    try {
      const made = await api.createUser({ email, password, role })
      toast.success(`${made.email} created`)
      setCreating(false)
      load()
    } catch (e) {
      setCreateError(e instanceof Error ? e.message : 'Could not create the user')
    } finally {
      setBusy(false)
    }
  }

  const openReset = (u: UserRow) => {
    setResetting(u)
    setNewPassword('')
    setConfirmPassword('')
    setResetError(null)
  }

  const resetPassword = async (u: UserRow) => {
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

  // Open until it's done, and a refusal (someone more powerful) stays in it, as a pipeline
  // delete's does.
  const remove = async (u: UserRow) => {
    setBusy(true)
    setDeleteError(null)
    try {
      await api.deleteUser(u.id)
      toast.success(`${u.email} deleted`)
      setPendingDelete(null)
      load()
    } catch (e) {
      setDeleteError(e instanceof Error ? e.message : 'Delete failed')
    } finally {
      setBusy(false)
    }
  }

  const shown = (users ?? []).filter((u) => u.email.toLowerCase().includes(emailFilter.trim().toLowerCase()))
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Users</h1>
          <span className="subtitle">
            Who can sign in, and which role each person has. Roles decide what they may do.
          </span>
        </div>
      </div>

      {error && <ErrorText>{error}</ErrorText>}

      <div className="list-card">
        <div className="table-filters">
          <div className="list-lead">
            <RefreshButton what="users" onRefresh={load} />
          </div>
          <div className="list-actions">
            <NameFilter
              word="Email"
              ariaLabel="Filter users by email"
              value={emailFilter}
              onChange={(v) => url.set({ email: v })}
            />
            {can('users:create') && (
              <button type="button" className="btn" onClick={openCreate}>
                <PlusIcon />
                New user
              </button>
            )}
          </div>
        </div>
        <TableScroll>
          <table className="grid">
            <thead>
              <tr>
                <th className="grow">Email</th>
                <th>Role</th>
                <th className="actions-cell" />
              </tr>
            </thead>
            <tbody>
              {shown.map((u) => {
                const isSelf = u.id === me?.id
                const beyond = outranks(u)
                const roleText = u.role_name
                const options = roleOptions.some((o) => o.value === u.role)
                  ? roleOptions
                  : [...roleOptions, { value: u.role, label: roleText, disabled: true, note: undefined }]
                return (
                  <tr key={u.id}>
                    <FullText text={u.email}>
                      <td className="grow">
                        {u.email}
                        {isSelf && <span className="muted small"> · you</span>}
                      </td>
                    </FullText>
                    <td data-label="Role">
                      {isSelf || beyond || !can('users:set_role') || roles.length === 0 ? (
                        // The server refuses these; don't offer the control.
                        <span className="tag word">{roleText}</span>
                      ) : (
                        <Select
                          ariaLabel={`Role for ${u.email}`}
                          value={u.role}
                          options={options}
                          // Asked first: the select used to save on choice, so one stray click
                          // changed what someone could do.
                          onChange={(v) => {
                            if (v === u.role) return
                            setRoleError(null)
                            setRoleChange({ user: u, to: v })
                          }}
                        />
                      )}
                    </td>
                    <td className="actions-cell">
                      <div className="row-actions">
                        {/* Your own goes through Change password, which asks for the current one. */}
                        {can('users:update') && !beyond && !isSelf && (
                          <Tooltip text="Reset password">
                            <button
                              type="button"
                              className="btn-icon"
                              disabled={busy}
                              aria-label={`Reset password for ${u.email}`}
                              onClick={() => openReset(u)}
                            >
                              <LockIcon />
                            </button>
                          </Tooltip>
                        )}
                        {!isSelf && can('users:delete') && !beyond && (
                          <DeleteButton
                            label={`Delete ${u.email}`}
                            title="Delete user"
                            disabled={busy}
                            onClick={() => {
                              setDeleteError(null)
                              setPendingDelete(u)
                            }}
                          />
                        )}
                        {/* Keeps Reset password in line with the rows that can be deleted. */}
                        {(isSelf || beyond) && can('users:delete') && (
                          <span className="action-slot" aria-hidden="true" />
                        )}
                      </div>
                    </td>
                  </tr>
                )
              })}
              {listStatus(users, errors.users ?? null) === 'loading' && <SkeletonRows />}
              {users && users.length > 0 && shown.length === 0 && (
                <EmptyRow
                  colSpan={3}
                  title={`No users match “${emailFilter}”`}
                  clear={{ label: 'Clear filter', onClick: () => url.set({ email: null }) }}
                />
              )}
              {listStatus(users, errors.users ?? null) === 'empty' && (
                <EmptyRow colSpan={3} title="No users" />
              )}
            </tbody>
          </table>
        </TableScroll>
        <ListFoot shown={shown.length} total={users?.length ?? null} noun={['user', 'users']} />
      </div>

      {creating && (
        <ConfirmDialog
          title="New user"
          confirmLabel="Create user"
          danger={false}
          asForm
          busy={busy}
          canConfirm={email.trim() !== '' && newPasswordReady(password, passwordConfirm)}
          why={email.trim() === '' ? 'Enter an email.' : newPasswordProblem(password, passwordConfirm)}
          error={createError}
          onConfirm={() => void create()}
          onCancel={() => setCreating(false)}
        >
          <label className="modal-typed">
            <span>
              Email<span aria-hidden="true"> *</span>
            </span>
            {/* users.email is 320 characters, as schemas.Email allows. */}
            <input
              type="email"
              value={email}
              maxLength={320}
              onChange={(e) => setEmail(e.target.value)}
              required
            />
          </label>
          <label className="modal-typed">
            <span>
              Initial password<span aria-hidden="true"> *</span>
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
              Confirm initial password<span aria-hidden="true"> *</span>
            </span>
            <input
              type="password"
              autoComplete="new-password"
              value={passwordConfirm}
              onChange={(e) => setPasswordConfirm(e.target.value)}
              required
            />
          </label>
          {passwordMismatch(password, passwordConfirm) && (
            <p className="muted small">{passwordMismatch(password, passwordConfirm)}</p>
          )}
          <label className="modal-typed">
            <span>Role</span>
            <Select ariaLabel="Role" value={role} options={roleOptions} onChange={setRole} />
          </label>
        </ConfirmDialog>
      )}
      {roleChange && (
        <ConfirmDialog
          title="Change role"
          body={
            <>
              <strong>{roleChange.user.email}</strong> becomes <strong>{roleName(roleChange.to)}</strong>,
              where they were {roleName(roleChange.user.role)}. It takes effect at once.{' '}
              {roleDifference(roleChange.user.role, roleChange.to)}
            </>
          }
          confirmLabel="Change role"
          danger={false}
          busy={busy}
          error={roleError}
          onConfirm={() => void changeRole(roleChange)}
          onCancel={() => setRoleChange(null)}
        />
      )}
      {resetting && (
        <ConfirmDialog
          title="Reset password"
          body={
            <>
              <strong>{resetting.email}</strong> will be signed out everywhere and must use the new password.
            </>
          }
          confirmLabel="Reset password"
          danger={false}
          busy={busy}
          canConfirm={newPasswordReady(newPassword, confirmPassword)}
          why={newPasswordProblem(newPassword, confirmPassword)}
          asForm
          error={resetError}
          onConfirm={() => void resetPassword(resetting)}
          onCancel={() => setResetting(null)}
        >
          <label className="modal-typed">
            <span>
              New password<span aria-hidden="true"> *</span>
            </span>
            <input
              type="password"
              autoComplete="new-password"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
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
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              required
            />
          </label>
          {passwordMismatch(newPassword, confirmPassword) && (
            <p className="muted small">{passwordMismatch(newPassword, confirmPassword)}</p>
          )}
          <KeysMadeBy userId={resetting.id} />
        </ConfirmDialog>
      )}
      {pendingDelete && (
        <ConfirmDialog
          title="Delete user"
          body={
            <>
              <strong>{pendingDelete.email}</strong> will lose access to this organization immediately. An
              account that belongs to no other organization is deleted.
            </>
          }
          busy={busy}
          error={deleteError}
          onConfirm={() => void remove(pendingDelete)}
          onCancel={() => setPendingDelete(null)}
        >
          <KeysMadeBy userId={pendingDelete.id} />
        </ConfirmDialog>
      )}
    </div>
  )
}
