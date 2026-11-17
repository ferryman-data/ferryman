import { useId, useState } from 'react'
import { api, type PermissionInfo, type Role } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useCan } from '../auth/permissions'
import { useToast } from '../toast/ToastContext'
import ConfirmDialog from './ConfirmDialog'
import DeleteButton from './DeleteButton'
import { CANT_GRANT_NOTE, canGrant } from '../lib/roles'
import PermissionGrid from './PermissionGrid'
import ErrorText from './ErrorText'
import BusyLabel from './BusyLabel'

interface Props {
  catalog: PermissionInfo[]
  // Absent: a new role.
  existing?: Role
  onDone: () => void
}

export default function RoleForm({ catalog, existing, onDone }: Props) {
  const { user: me } = useAuth()
  const can = useCan()
  const toast = useToast()
  const [name, setName] = useState(existing?.name ?? '')
  const [description, setDescription] = useState(existing?.description ?? '')
  const [perms, setPerms] = useState<Set<string>>(new Set(existing?.permissions ?? []))
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  // The delete's refusal is the dialog's, and the save's the form's: one slot showed a failed
  // save in a dialog that had asked nothing yet, and a refused delete as a failed save.
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [confirmingDelete, setConfirmingDelete] = useState(false)

  const mine = me?.permissions ?? []
  let lockedReason: string | null = null
  if (existing?.builtin) lockedReason = "Built-in roles can't be changed."
  else if (existing && existing.id === me?.role) lockedReason = "You hold this role, so you can't change it."
  else if (existing && !canGrant(existing, mine))
    lockedReason = 'This role allows more than yours, so you can only read it.'
  else if (existing && !can('roles:update')) lockedReason = 'You can see this role but not change it.'
  const editable = lockedReason === null
  const noteId = useId()
  const whyId = useId()
  const someUngrantable = editable && catalog.some((c) => !mine.includes(c.permission))

  const why = name.trim() ? null : 'Give the role a name.'

  const save = async () => {
    setBusy(true)
    setFormError(null)
    const body = {
      name: name.trim(),
      description: description.trim() || null,
      permissions: [...perms].sort(),
    }
    try {
      if (existing) await api.updateRole(existing.id, body)
      else await api.createRole(body)
      toast.success(`${body.name}: role saved`)
      onDone()
    } catch (e) {
      setFormError(e instanceof Error ? e.message : 'Save failed')
    } finally {
      setBusy(false)
    }
  }

  const remove = async () => {
    if (!existing) return
    setBusy(true)
    setDeleteError(null)
    try {
      await api.deleteRole(existing.id)
      toast.success(`${existing.name}: role deleted`)
      setConfirmingDelete(false)
      onDone()
    } catch (e) {
      setDeleteError(e instanceof Error ? e.message : 'Delete failed')
    } finally {
      setBusy(false)
    }
  }

  const inUse = existing !== undefined && existing.user_count > 0
  const usersText = (n: number) => (n === 1 ? '1 user has this role' : `${n} users have this role`)

  return (
    <>
      <form
        className="card form roles-editor"
        noValidate
        onSubmit={(e) => {
          e.preventDefault()
          if (editable && name.trim() && !busy) void save()
        }}
      >
        {lockedReason && (
          <p className="muted small" role="status">
            {lockedReason}
          </p>
        )}
        {formError && <ErrorText>{formError}</ErrorText>}
        <div className="role-fields">
          <label>
            <span>
              Name<span aria-hidden="true"> *</span>
            </span>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              disabled={!editable}
              maxLength={60}
              required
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
        {someUngrantable && (
          <span id={noteId} className="muted small">
            {CANT_GRANT_NOTE}
          </span>
        )}
        <PermissionGrid
          catalog={catalog}
          perms={perms}
          onChange={setPerms}
          mine={mine}
          noteId={noteId}
          locked={!editable}
        />
        <div className="actions">
          {editable && (
            <button type="submit" disabled={busy || Boolean(why)} aria-describedby={why ? whyId : undefined}>
              <BusyLabel busy={busy} doing="Saving…">
                Save role
              </BusyLabel>
            </button>
          )}
          <button type="button" className="link" onClick={onDone}>
            {editable ? 'Cancel' : 'Back to roles'}
          </button>
          {existing && !existing.builtin && can('roles:delete') && (
            <>
              <DeleteButton
                label={`Delete ${existing.name}`}
                title="Delete role"
                reason={inUse ? usersText(existing.user_count) : null}
                disabled={busy}
                onClick={() => {
                  setDeleteError(null)
                  setConfirmingDelete(true)
                }}
              />
              {inUse && (
                <span className="muted small">
                  {usersText(existing.user_count)}. Give them another role first.
                </span>
              )}
            </>
          )}
        </div>
        {editable && why && (
          <p id={whyId} className="muted small wizard-why">
            {why}
          </p>
        )}
      </form>

      {confirmingDelete && existing && (
        <ConfirmDialog
          title="Delete role"
          body={
            <>
              <strong>{existing.name}</strong> will be removed. This cannot be undone.
            </>
          }
          confirmLabel="Delete role"
          error={deleteError}
          busy={busy}
          onConfirm={() => void remove()}
          onCancel={() => setConfirmingDelete(false)}
        />
      )}
    </>
  )
}
