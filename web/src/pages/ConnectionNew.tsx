import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type ConnectorCatalogEntry } from '../api/client'
import ConnectionForm from '../components/ConnectionForm'
import { loadFailed } from '../lib/errors'

export default function ConnectionNew() {
  const navigate = useNavigate()
  const [catalog, setCatalog] = useState<ConnectorCatalogEntry[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .catalogConnectors()
      .then(setCatalog)
      .catch((e) => setError(loadFailed('the connector catalog', e)))
  }, [])

  return (
    <div>
      <div className="page-head">
        <h2>New connection</h2>
      </div>
      {error && <p className="error">{error}</p>}
      <ConnectionForm
        catalog={catalog}
        onCreated={() => navigate('/connections')}
        onCancel={() => navigate('/connections')}
      />
    </div>
  )
}
