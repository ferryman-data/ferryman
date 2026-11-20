import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, type PermissionInfo, type Role } from '../api/client'
import Breadcrumb from '../components/Breadcrumb'
import FormSkeleton from '../components/FormSkeleton'
import PageState from '../components/PageState'
import RoleForm from '../components/RoleForm'
import { loadFailed } from '../lib/errors'

// Keyed on the id, so moving between roles never shows the previous one's fields.
export default function RoleEdit() {
  const { id } = useParams<{ id: string }>()
  return <RoleEditPage key={id} id={id} />
}

function RoleEditPage({ id }: { id: string | undefined }) {
  const navigate = useNavigate()
  const [catalog, setCatalog] = useState<PermissionInfo[] | null>(null)
  const [role, setRole] = useState<Role | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .rolePermissions()
      .then(setCatalog)
      .catch((e) => setError(loadFailed('the permission list', e)))
    // The built-in roles have no row of their own, so a role is read from the list.
    api
      .listRoles()
      .then((all) => {
        const found = all.find((r) => r.id === id)
        if (found) setRole(found)
        else setError('Role not found. It may have been deleted.')
      })
      .catch((e) => setError(loadFailed('this role', e)))
  }, [id])

  // The form waits for the permission list too, or it showed a grid with no boxes.
  if (error || !role || !catalog)
    return (
      <PageState
        section={{ label: 'Roles', to: '/admin/roles' }}
        error={error}
        loading={
          <FormSkeleton
            className="card form roles-editor"
            fields={2}
            fieldsClass="role-fields"
            groups={6}
            label="Loading the role…"
          />
        }
      />
    )

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb trail={[{ label: 'Roles', to: '/admin/roles' }, { label: role.name }]} />
        </div>
      </div>
      <RoleForm catalog={catalog} existing={role} onDone={() => navigate('/admin/roles')} />
    </div>
  )
}
