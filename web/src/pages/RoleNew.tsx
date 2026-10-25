import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type PermissionInfo } from '../api/client'
import Breadcrumb from '../components/Breadcrumb'
import RoleForm from '../components/RoleForm'
import { loadFailed } from '../lib/errors'

export default function RoleNew() {
  const navigate = useNavigate()
  const [catalog, setCatalog] = useState<PermissionInfo[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .rolePermissions()
      .then(setCatalog)
      .catch((e) => setError(loadFailed('the permission list', e)))
  }, [])

  return (
    <div>
      <div className="page-head">
        <Breadcrumb trail={[{ label: 'Roles', to: '/admin/roles' }, { label: 'New role' }]} />
      </div>
      {error && <p className="error">{error}</p>}
      <RoleForm catalog={catalog} onDone={() => navigate('/admin/roles')} />
    </div>
  )
}
