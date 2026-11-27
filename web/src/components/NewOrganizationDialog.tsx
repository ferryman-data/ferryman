import { useState } from 'react'
import { api, type Organization } from '../api/client'
import ConfirmDialog from './ConfirmDialog'

interface Props {
  // The organization was made; the caller switches to it.
  onCreated: (organization: Organization) => void
  onClose: () => void
}

// Another organization in the deployment, for someone who holds organization:create. It starts
// empty, its maker its Admin; a refusal (a name another organization has) stays in the dialog.
export default function NewOrganizationDialog({ onCreated, onClose }: Props) {
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const create = async () => {
    setBusy(true)
    setError(null)
    try {
      onCreated(await api.createOrganization(name.trim()))
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not create the organization')
      setBusy(false)
    }
  }

  return (
    <ConfirmDialog
      title="New organization"
      body="It starts empty, with its own users, roles, connections and pipelines. You become its Admin and switch to it."
      confirmLabel="Create organization"
      danger={false}
      asForm
      busy={busy}
      canConfirm={name.trim() !== ''}
      why={name.trim() === '' ? 'Enter a name.' : null}
      error={error}
      onConfirm={() => void create()}
      onCancel={onClose}
    >
      <label className="modal-typed">
        <span>
          Name<span aria-hidden="true"> *</span>
        </span>
        {/* tenants.name is 255 characters, as schemas.Name allows. */}
        <input value={name} maxLength={255} onChange={(e) => setName(e.target.value)} required />
      </label>
    </ConfirmDialog>
  )
}
