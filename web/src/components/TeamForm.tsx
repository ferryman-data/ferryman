import { useId, useState } from 'react'
import { api, type Team, type UserRow } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useCan } from '../auth/permissions'
import { useToast } from '../toast/ToastContext'
import ConfirmDialog from './ConfirmDialog'
import DeleteButton from './DeleteButton'
import ErrorText from './ErrorText'
import BusyLabel from './BusyLabel'

interface Props {
  // The organization's users, to tick; null for someone who can only read the team.
  users: UserRow[] | null
  // Absent: a new team.
  existing?: Team
  onDone: () => void
}

export default function TeamForm({ users, existing, onDone }: Props) {
  const { user: me } = useAuth()
  const can = useCan()
  const toast = useToast()
  const [name, setName] = useState(existing?.name ?? '')
  const [description, setDescription] = useState(existing?.description ?? '')
  const [members, setMembers] = useState<Set<string>>(new Set(existing?.members.map((m) => m.id) ?? []))
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  // The delete's refusal is the dialog's, and the save's the form's, as on a role.
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [confirmingDelete, setConfirmingDelete] = useState(false)

  const editable = existing ? can('teams:update') : can('teams:create')
  // The API's rule (teams.update_team): a member uses every connection restricted to the team,
  // so only an Admin or someone already in it adds one. A new team has nothing restricted to it.
  const was = new Set(existing?.members.map((m) => m.id) ?? [])
  const mayAdd = !existing || me?.role === 'ADMIN' || (me !== null && was.has(me.id))
  const whyId = useId()
  const why = name.trim() ? null : 'Give the team a name.'

  const save = async () => {
    setBusy(true)
    setFormError(null)
    const body = { name: name.trim(), description: description.trim() || null, member_ids: [...members] }
    try {
      if (existing) await api.updateTeam(existing.id, body)
      else await api.createTeam(body)
      toast.success(`${body.name}: team saved`)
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
      await api.deleteTeam(existing.id)
      toast.success(`${existing.name}: team deleted`)
      setConfirmingDelete(false)
      onDone()
    } catch (e) {
      setDeleteError(e instanceof Error ? e.message : 'Delete failed')
    } finally {
      setBusy(false)
    }
  }

  // Someone who can't list users still reads who is in the team, from the team itself.
  const rows = users ?? (existing?.members ?? []).map((m) => ({ id: m.id, email: m.email }))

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
        {!editable && (
          <p className="muted small" role="status">
            You can see this team but not change it.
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
        <fieldset className="perm-group">
          <legend>Members</legend>
          <span className="muted small">
            A member can use the connections and cloud credentials restricted to this team, and change and run
            the pipelines on those connections. What they may do there is still their role's.
            {editable && !mayAdd && ' Only an Admin or a member of the team can add members to it.'}
          </span>
          {rows.map((u) => (
            <label key={u.id} className="perm">
              <input
                type="checkbox"
                checked={members.has(u.id)}
                disabled={!editable || (!mayAdd && !was.has(u.id))}
                onChange={(e) =>
                  setMembers((current) => {
                    const next = new Set(current)
                    if (e.target.checked) next.add(u.id)
                    else next.delete(u.id)
                    return next
                  })
                }
              />
              {u.email}
            </label>
          ))}
          {rows.length === 0 && <span className="muted small">Nobody is in this team.</span>}
        </fieldset>
        <div className="actions">
          {editable && (
            <button type="submit" disabled={busy || Boolean(why)} aria-describedby={why ? whyId : undefined}>
              <BusyLabel busy={busy} doing="Saving…">
                Save team
              </BusyLabel>
            </button>
          )}
          <button type="button" className="link" onClick={onDone}>
            {editable ? 'Cancel' : 'Back to teams'}
          </button>
          {existing && can('teams:delete') && (
            <DeleteButton
              label={`Delete ${existing.name}`}
              title="Delete team"
              reason={null}
              disabled={busy}
              onClick={() => {
                setDeleteError(null)
                setConfirmingDelete(true)
              }}
            />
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
          title="Delete team"
          body={
            <>
              <strong>{existing.name}</strong> will be removed. Its members keep their accounts and roles.
              This cannot be undone.
            </>
          }
          confirmLabel="Delete team"
          error={deleteError}
          busy={busy}
          onConfirm={() => void remove()}
          onCancel={() => setConfirmingDelete(false)}
        />
      )}
    </>
  )
}
