import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, type SecretStore } from '../api/client'
import Breadcrumb from '../components/Breadcrumb'
import SecretStoreForm from '../components/SecretStoreForm'
import FormSkeleton from '../components/FormSkeleton'
import PageState from '../components/PageState'
import { loadFailed } from '../lib/errors'

// Keyed on the id, so moving between stores never shows the previous one's fields.
export default function SecretStoreEdit() {
  const { id } = useParams<{ id: string }>()
  return <SecretStoreEditPage key={id} id={id ?? ''} />
}

function SecretStoreEditPage({ id }: { id: string }) {
  const navigate = useNavigate()
  const [store, setStore] = useState<SecretStore | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .getSecretStore(id)
      .then(setStore)
      .catch((e) => setError(loadFailed('this secret store', e)))
  }, [id])

  if (error || !store)
    return (
      <PageState
        section={{ label: 'Organization', to: '/admin/organization' }}
        error={error}
        loading={
          <FormSkeleton className="card form form-page" fields={6} label="Loading the secret store…" />
        }
      />
    )

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb trail={[{ label: 'Organization', to: '/admin/organization' }, { label: store.name }]} />
        </div>
      </div>
      <SecretStoreForm existing={store} onDone={() => navigate('/admin/organization')} />
    </div>
  )
}
