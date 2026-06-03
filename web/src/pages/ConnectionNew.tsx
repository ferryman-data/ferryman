import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type ConnectorCatalogEntry } from '../api/client'
import ConnectionForm from '../components/ConnectionForm'

export default function ConnectionNew() {
  const navigate = useNavigate()
  const [catalog, setCatalog] = useState<ConnectorCatalogEntry[]>([])

  useEffect(() => {
    api.catalogConnectors().then(setCatalog).catch(() => undefined)
  }, [])

  return (
    <div>
      <div className="page-head">
        <h2>New connection</h2>
      </div>
      <ConnectionForm
        catalog={catalog}
        onCreated={() => navigate('/connections')}
        onCancel={() => navigate('/connections')}
      />
    </div>
  )
}
