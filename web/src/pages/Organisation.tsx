import { useState } from 'react'
import { api } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useToast } from '../toast/ToastContext'

// A deployment is one organisation: every user, connection, pipeline and key belongs to it.
// Its only setting is its name, shown in the sidebar.
export default function Organisation() {
  const { user, reload } = useAuth()
  const toast = useToast()
  const current = user?.tenant_name ?? ''
  const [nameEdit, setNameEdit] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const name = nameEdit ?? current
  const unchanged = name.trim() === current

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      const out = await api.renameOrganisation(name.trim())
      await reload()
      setNameEdit(null)
      toast.success(`Organisation renamed to ${out.name}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not rename the organisation')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Organisation</h1>
          <span className="subtitle">
            Everyone who signs in here works in this one organisation. Its name shows in the sidebar.
          </span>
        </div>
      </div>
      <form
        className="card form"
        noValidate
        onSubmit={(e) => {
          e.preventDefault()
          if (!busy && name.trim() && !unchanged) void save()
        }}
      >
        {error && <p className="error">{error}</p>}
        <label>
          Name
          <input value={name} maxLength={255} onChange={(e) => setNameEdit(e.target.value)} />
        </label>
        <div className="actions">
          <button type="submit" disabled={busy || !name.trim() || unchanged}>
            {busy ? 'Saving…' : 'Save name'}
          </button>
        </div>
      </form>
    </div>
  )
}
