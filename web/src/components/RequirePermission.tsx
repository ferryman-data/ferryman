import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import { canDo } from '../auth/permissions'

// Cosmetic only. The API is the boundary: a user who reaches this route by typing the URL
// would get a 403 from every call regardless. This exists so they get an explanation instead
// of a raw error string from a failed fetch.
export default function RequirePermission({
  permission,
  children,
}: {
  permission: string
  children: ReactNode
}) {
  const { user } = useAuth()
  if (canDo(user, permission)) return <>{children}</>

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
          This page needs <span className="tag">{permission}</span>. Your account has the{' '}
          <span className="tag">{user?.role ?? 'MEMBER'}</span> role. Ask an administrator if you
          need access.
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
