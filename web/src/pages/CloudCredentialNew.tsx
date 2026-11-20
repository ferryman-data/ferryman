import { useNavigate } from 'react-router-dom'
import Breadcrumb from '../components/Breadcrumb'
import CloudCredentialForm from '../components/CloudCredentialForm'

export default function CloudCredentialNew() {
  const navigate = useNavigate()
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb
            trail={[{ label: 'Organization', to: '/admin/organization' }, { label: 'New cloud credential' }]}
          />
        </div>
      </div>
      <CloudCredentialForm onDone={() => navigate('/admin/organization')} />
    </div>
  )
}
