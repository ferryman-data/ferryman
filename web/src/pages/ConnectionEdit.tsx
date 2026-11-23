import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, type Connection, type ConnectorCatalogEntry } from '../api/client'
import ConnectionForm from '../components/ConnectionForm'
import Breadcrumb from '../components/Breadcrumb'
import FormSkeleton from '../components/FormSkeleton'
import PageState from '../components/PageState'
import { loadFailed } from '../lib/errors'
import { useToast } from '../toast/ToastContext'
import { useCan } from '../auth/permissions'
import ConnectionStateActions from '../components/ConnectionStateActions'
import { pipelineStatusClass, statusLabel } from '../lib/runs'

// Keyed on the id: a reused instance kept the previous connection (and its error) on screen.
export default function ConnectionEdit() {
  const { id } = useParams<{ id: string }>()
  return <ConnectionEditPage key={id} id={id} />
}

function ConnectionEditPage({ id }: { id: string | undefined }) {
  const navigate = useNavigate()
  const toast = useToast()
  const can = useCan()
  const [catalog, setCatalog] = useState<ConnectorCatalogEntry[] | null>(null)
  const [existing, setExisting] = useState<Connection | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .catalogConnectors()
      .then(setCatalog)
      .catch((e) => setError(loadFailed('the connector catalog', e)))
    if (id) {
      api
        .getConnection(id)
        .then(setExisting)
        .catch((e) => setError(loadFailed('this connection', e)))
    }
  }, [id])

  // The form waits for the catalog too, or it showed a connection with none of its fields.
  if (error || !existing || !catalog)
    return (
      <PageState
        section={{ label: 'Connections', to: '/connections' }}
        error={error}
        loading={<FormSkeleton className="card form form-page" fields={8} label="Loading the connection…" />}
      />
    )

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb
            trail={[
              { label: 'Connections', to: '/connections' },
              { label: existing.name },
              { label: 'Edit' },
            ]}
          />
          {/* Its own state, said where it is edited: the page someone repointing a paused
              connection is on (#484). */}
          {existing.status && existing.status !== 'ACTIVE' && (
            <span className="subtitle">
              <span className={pipelineStatusClass(existing.status)}>{statusLabel(existing.status)}</span>
            </span>
          )}
        </div>
        {can('connections:update') && existing.usable && (
          <div className="row-actions">
            <ConnectionStateActions connection={existing} onChanged={setExisting} />
          </div>
        )}
      </div>
      <ConnectionForm
        catalog={catalog}
        existing={existing}
        onCreated={(saved) => {
          if (saved && saved.restarted.length > 0)
            toast.success(
              `Restarted from the beginning, since this change moves them: ${saved.restarted.map((p) => p.name).join(', ')}`,
            )
          if (saved && saved.warnings.length > 0) toast.error(saved.warnings.join(' '))
          navigate('/connections')
        }}
        onCancel={() => navigate('/connections')}
      />
    </div>
  )
}
