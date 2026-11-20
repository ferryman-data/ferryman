import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, type CloudCredential } from '../api/client'
import Breadcrumb from '../components/Breadcrumb'
import CloudCredentialForm from '../components/CloudCredentialForm'
import FormSkeleton from '../components/FormSkeleton'
import PageState from '../components/PageState'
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

  if (error || !credential)
    return (
      <PageState
        section={{ label: 'Organization', to: '/admin/organization' }}
        error={error}
        loading={
          <FormSkeleton className="card form form-page" fields={6} label="Loading the cloud credential…" />
        }
      />
    )

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb
            trail={[{ label: 'Organization', to: '/admin/organization' }, { label: credential.name }]}
          />
        </div>
      </div>
      <CloudCredentialForm existing={credential} onDone={() => navigate('/admin/organization')} />
    </div>
  )
}
