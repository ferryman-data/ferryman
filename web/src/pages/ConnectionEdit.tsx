import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, type Connection, type ConnectorCatalogEntry } from '../api/client'
import ConnectionForm from '../components/ConnectionForm'

export default function ConnectionEdit() {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const [catalog, setCatalog] = useState<ConnectorCatalogEntry[]>([])
  const [existing, setExisting] = useState<Connection | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api.catalogConnectors().then(setCatalog).catch(() => undefined)
    if (id) api.getConnection(id).then(setExisting).catch((e) => setError(String(e)))
  }, [id])

  if (error) return <p className="error">{error}</p>
  if (!existing) return <div className="muted">Loading…</div>

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h2>Edit connection</h2>
          <span className="subtitle">
            <span className="mono">{existing.name}</span>
          </span>
        </div>
      </div>
      <ConnectionForm
        catalog={catalog}
        existing={existing}
        onCreated={() => navigate('/connections')}
        onCancel={() => navigate('/connections')}
      />
    </div>
  )
}