import { useNavigate } from 'react-router-dom'
import Breadcrumb from '../components/Breadcrumb'
import CloudCredentialForm from '../components/CloudCredentialForm'

export default function CloudCredentialNew() {
  const navigate = useNavigate()
  return (
    <div>
      <div className="page-head">
        <Breadcrumb
          trail={[{ label: 'Organisation', to: '/admin/organisation' }, { label: 'New cloud credential' }]}
        />
      </div>
      <CloudCredentialForm onDone={() => navigate('/admin/organisation')} />
    </div>
  )
}
