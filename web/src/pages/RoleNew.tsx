import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type PermissionInfo } from '../api/client'
import Breadcrumb from '../components/Breadcrumb'
import RoleForm from '../components/RoleForm'
import { loadFailed } from '../lib/errors'
import ErrorText from '../components/ErrorText'
import FormSkeleton from '../components/FormSkeleton'

export default function RoleNew() {
  const navigate = useNavigate()
  const [catalog, setCatalog] = useState<PermissionInfo[] | null>(null)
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
        <div className="titles">
          <Breadcrumb trail={[{ label: 'Roles', to: '/admin/roles' }, { label: 'New role' }]} />
        </div>
      </div>
      {/* Not before the permission list: the grid showed no boxes, and stayed empty under an error. */}
      {error ? (
        <ErrorText>{error}</ErrorText>
      ) : catalog ? (
        <RoleForm catalog={catalog} onDone={() => navigate('/admin/roles')} />
      ) : (
        <FormSkeleton
          className="card form roles-editor"
          fields={2}
          fieldsClass="role-fields"
          groups={6}
          label="Loading the permissions…"
        />
      )}
    </div>
  )
}
