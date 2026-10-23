import { useEffect, useState } from 'react'
import { api, type PermissionInfo, type Role } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useCan } from '../auth/permissions'
import { useToast } from '../toast/ToastContext'
import ConfirmDialog from '../components/ConfirmDialog'
import DeleteButton from '../components/DeleteButton'
import { loadFailed } from '../lib/errors'
import { listStatus } from '../lib/listState'
import { canGrant, groupPermissions, withImplied, withoutDependents } from '../lib/roles'

const NEW = 'new'

export default function AdminRoles() {
  const { user: me } = useAuth()
  const can = useCan()
  const toast = useToast()
  const [roles, setRoles] = useState<Role[] | null>(null)
  const [catalog, setCatalog] = useState<PermissionInfo[]>([])
  const [error, setError] = useState<string | null>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [perms, setPerms] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [confirmingDelete, setConfirmingDelete] = useState(false)

  const mine = me?.permissions ?? []

  const load = () => {
    api
      .listRoles()
      .then((r) => {
        setRoles(r)
        setError(null)
      })
      .catch((e) => setError(loadFailed('roles', e)))
  }
  useEffect(() => {
    load()
    api
      .rolePermissions()
      .then(setCatalog)
      .catch((e) => setError(loadFailed('the permission list', e)))
  }, [])

  const current = roles?.find((r) => r.id === selected) ?? null
  const creating = selected === NEW
  const holdsThis = current !== null && current.id === me?.role
  const exceedsMine = current !== null && !canGrant(current, mine)

  let lockedReason: string | null = null
  if (current?.builtin) lockedReason = "Built-in roles can't be changed."
  else if (holdsThis) lockedReason = "You hold this role, so you can't change it."
  else if (exceedsMine) lockedReason = 'This role allows more than yours, so you can only read it.'
  const editable = creating || (current !== null && lockedReason === null && can('roles:update'))

  const select = (role: Role | typeof NEW) => {
    setFormError(null)
    if (role === NEW) {
      setSelected(NEW)
      setName('')
      setDescription('')
      setPerms(new Set())
      return
    }
    setSelected(role.id)
    setName(role.name)
    setDescription(role.description ?? '')
    setPerms(new Set(role.permissions))
  }

  const toggle = (permission: string) =>
    setPerms((p) =>
      p.has(permission) ? withoutDependents(p, permission, catalog) : withImplied(p, permission, catalog),
    )

  const save = async () => {
    setBusy(true)
    setFormError(null)
    const body = {
      name: name.trim(),
      description: description.trim() || null,
      permissions: [...perms].sort(),
    }
    try {
      if (creating) await api.createRole(body)
      else if (current) await api.updateRole(current.id, body)
      toast.success(`${body.name}: role saved`)
      setSelected(null)
      load()
    } catch (e) {
      setFormError(e instanceof Error ? e.message : 'Save failed')
    } finally {
      setBusy(false)
    }
  }

  const remove = async () => {
    if (!current) return
    setBusy(true)
    setFormError(null)
    try {
      await api.deleteRole(current.id)
      toast.success(`${current.name}: role deleted`)
      setConfirmingDelete(false)
      setSelected(null)
      load()
    } catch (e) {
      setFormError(e instanceof Error ? e.message : 'Delete failed')
    } finally {
      setBusy(false)
    }
  }

  const inUse = current !== null && current.user_count > 0
  const usersText = (n: number) => (n === 1 ? '1 user has this role' : `${n} users have this role`)

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Roles</h1>
          <span className="subtitle">
            What each kind of user may do. Admin and Member are built in; add your own.
          </span>
        </div>
        {can('roles:create') && (
          <button type="button" onClick={() => select(NEW)}>
            + New role
          </button>
        )}
      </div>
      {error && <p className="error">{error}</p>}

      <div className="table-scroll">
        <table className="grid">
          <thead>
            <tr>
              <th>Name</th>
              <th className="grow">Description</th>
              <th className="num">Users</th>
              <th className="num">Permissions</th>
            </tr>
          </thead>
          <tbody>
            {(roles ?? []).map((r) => (
              <tr key={r.id} className={r.id === selected ? 'selected' : undefined}>
                <td>
                  <button
                    type="button"
                    className="link"
                    aria-label={`Open ${r.name}`}
                    onClick={() => select(r)}
                  >
                    {r.name}
                  </button>{' '}
                  {r.builtin && <span className="tag">Built in</span>}
                </td>
                <td className="grow muted card-full" data-label="Description">
                  {r.description}
                </td>
                <td className="num" data-label="Users">
                  {r.user_count}
                </td>
                <td className="num" data-label="Permissions">
                  {r.permissions.length}
                </td>
              </tr>
            ))}
            {listStatus(roles, error) === 'loading' && (
              <tr>
                <td colSpan={4} className="muted">
                  Loading…
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {(creating || current) && (
        <form
          className="card form roles-editor"
          noValidate
          onSubmit={(e) => {
            e.preventDefault()
            if (editable && name.trim() && !busy) void save()
          }}
        >
          <h2>{creating ? 'New role' : current?.name}</h2>
          {lockedReason && (
            <p className="muted small" role="status">
              {lockedReason}
            </p>
          )}
          {formError && <p className="error">{formError}</p>}
          <div className="role-fields">
            <label>
              Name
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                disabled={!editable}
                maxLength={60}
              />
            </label>
            <label>
              Description
              <input
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                disabled={!editable}
                maxLength={255}
              />
            </label>
          </div>
          <div className="perm-groups">
            {groupPermissions(catalog).map((group) => (
              <fieldset key={group.label} className="perm-group">
                <legend>{group.label}</legend>
                {group.items.map((item) => (
                  <label key={item.permission} className="perm">
                    <input
                      type="checkbox"
                      aria-label={item.description}
                      checked={perms.has(item.permission)}
                      disabled={!editable || !mine.includes(item.permission)}
                      title={
                        editable && !mine.includes(item.permission)
                          ? "You don't hold this permission, so you can't grant it"
                          : undefined
                      }
                      onChange={() => toggle(item.permission)}
                    />
                    <span>{item.description}</span>
                  </label>
                ))}
              </fieldset>
            ))}
          </div>
          <div className="actions">
            {editable && (
              <button type="submit" disabled={busy || !name.trim()}>
                {busy ? 'Saving…' : 'Save role'}
              </button>
            )}
            <button type="button" className="link" onClick={() => setSelected(null)}>
              Close
            </button>
            {current && !current.builtin && can('roles:delete') && (
              <>
                <DeleteButton
                  label={`Delete ${current.name}`}
                  title={inUse ? usersText(current.user_count) : 'Delete role'}
                  disabled={busy || inUse}
                  onClick={() => setConfirmingDelete(true)}
                />
                {inUse && (
                  <span className="muted small">
                    {usersText(current.user_count)}. Give them another role first.
                  </span>
                )}
              </>
            )}
          </div>
        </form>
      )}

      {confirmingDelete && current && (
        <ConfirmDialog
          title="Delete role"
          body={
            <>
              <strong>{current.name}</strong> will be removed. This cannot be undone.
            </>
          }
          confirmLabel="Delete role"
          error={formError}
          busy={busy}
          onConfirm={() => void remove()}
          onCancel={() => setConfirmingDelete(false)}
        />
      )}
    </div>
  )
}
