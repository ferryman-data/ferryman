import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import { meetsNeed, needList, type PermissionNeed } from '../auth/permissions'

// Cosmetic only. The API is the boundary: a user who reaches this route by typing the URL
// would get a 403 from every call regardless. This exists so they get an explanation instead
// of a raw error string from a failed fetch. A page with sections for different permissions
// takes a list, and opens for any of them; one whose every request needs several takes `{ all }`.
export default function RequirePermission({
  permission,
  children,
}: {
  permission: PermissionNeed
  children: ReactNode
}) {
  const { user } = useAuth()
  if (meetsNeed(user?.permissions, permission)) return <>{children}</>
  const { all, permissions } = needList(permission)

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>No access</h1>
          <span className="subtitle">Your account doesn't have the permission this page needs.</span>
        </div>
      </div>
      <div className="card">
        <p className="muted">
          This page needs{' '}
          {permissions.map((p, i) => (
            <span key={p}>
              {i > 0 && (all ? ' and ' : ' or ')}
              <span className="tag">{p}</span>
            </span>
          ))}
          . Your account has the <span className="tag word">{user?.role_name ?? 'Member'}</span> role. Ask an
          administrator if you need access.
        </p>
        <p>
          <Link to="/" className="link">
            Back to Overview
          </Link>
        </p>
      </div>
    </div>
  )
}
