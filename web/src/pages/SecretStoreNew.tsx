import { useNavigate } from 'react-router-dom'
import Breadcrumb from '../components/Breadcrumb'
import SecretStoreForm from '../components/SecretStoreForm'

export default function SecretStoreNew() {
  const navigate = useNavigate()
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb
            trail={[{ label: 'Organization', to: '/admin/organization' }, { label: 'New secret store' }]}
          />
        </div>
      </div>
      <SecretStoreForm onDone={() => navigate('/admin/organization')} />
    </div>
  )
}
