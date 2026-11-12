import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, type Role } from '../api/client'
import { useCan } from '../auth/permissions'
import { loadFailed } from '../lib/errors'
import { listStatus } from '../lib/listState'
import ErrorText from '../components/ErrorText'

export default function AdminRoles() {
  const can = useCan()
  const navigate = useNavigate()
  const [roles, setRoles] = useState<Role[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .listRoles()
      .then(setRoles)
      .catch((e) => setError(loadFailed('roles', e)))
  }, [])

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Roles</h1>
          <span className="subtitle">
            What each kind of user may do. Admin and Member are built in; add your own.
          </span>
        </div>
        {can('roles:create') && (
          <Link to="/admin/roles/new" className="btn">
            New role
          </Link>
        )}
      </div>
      {error && <ErrorText>{error}</ErrorText>}

      <div className="table-scroll">
        <table className="grid">
          <thead>
            <tr>
              <th>Name</th>
              <th className="grow">Description</th>
              <th className="num">Users</th>
              <th className="num">Permissions</th>
            </tr>
          </thead>
          <tbody>
            {(roles ?? []).map((r) => (
              <tr
                key={r.id}
                className="clickable"
                onClick={(e) => {
                  // A click on the name link navigates by itself; the row must not push it again.
                  if (!(e.target as HTMLElement).closest('a')) navigate(`/admin/roles/${r.id}`)
                }}
              >
                <td>
                  <Link to={`/admin/roles/${r.id}`} className="link">
                    {r.name}
                  </Link>{' '}
                  {r.builtin && <span className="tag">Built in</span>}
                </td>
                <td className="grow muted card-full" data-label="Description">
                  {r.description}
                </td>
                <td className="num" data-label="Users">
                  {r.user_count}
                </td>
                <td className="num" data-label="Permissions">
                  {r.permissions.length}
                </td>
              </tr>
            ))}
            {listStatus(roles, error) === 'loading' && (
              <tr>
                <td colSpan={4} className="muted">
                  Loading…
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}
