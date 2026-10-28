import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, type CloudCredential } from '../api/client'
import Breadcrumb from '../components/Breadcrumb'
import CloudCredentialForm from '../components/CloudCredentialForm'
import { loadFailed } from '../lib/errors'

// Keyed on the id, so moving between credentials never shows the previous one's fields.
export default function CloudCredentialEdit() {
  const { id } = useParams<{ id: string }>()
  return <CloudCredentialEditPage key={id} id={id ?? ''} />
}

function CloudCredentialEditPage({ id }: { id: string }) {
  const navigate = useNavigate()
  const [credential, setCredential] = useState<CloudCredential | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .getCloudCredential(id)
      .then(setCredential)
      .catch((e) => setError(loadFailed('this cloud credential', e)))
  }, [id])

  if (error) return <p className="error">{error}</p>
  if (!credential) return <div className="muted">Loading…</div>

  return (
    <div>
      <div className="page-head">
        <Breadcrumb
          trail={[{ label: 'Organization', to: '/admin/organization' }, { label: credential.name }]}
        />
      </div>
      <CloudCredentialForm existing={credential} onDone={() => navigate('/admin/organization')} />
    </div>
  )
}
