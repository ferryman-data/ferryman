import { useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { api, type ConnectorCatalogEntry } from '../api/client'
import ConnectionForm from '../components/ConnectionForm'
import Breadcrumb from '../components/Breadcrumb'
import { loadFailed } from '../lib/errors'

export default function ConnectionNew() {
  const navigate = useNavigate()
  // The pipeline wizard links here when a route is missing a connection; its draft is in
  // sessionStorage, so going back to it resumes where the user left off.
  const [params] = useSearchParams()
  const back = params.get('from') === 'wizard' ? '/pipelines/new' : '/connections'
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
        <Breadcrumb trail={[{ label: 'Connections', to: '/connections' }, { label: 'New connection' }]} />
      </div>
      {error && <p className="error">{error}</p>}
      <ConnectionForm
        catalog={catalog}
        onCreated={() => navigate(back)}
        onCancel={() => navigate(back)}
      />
    </div>
  )
}
