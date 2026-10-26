import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import { canDo } from '../auth/permissions'

// Cosmetic only. The API is the boundary: a user who reaches this route by typing the URL
// would get a 403 from every call regardless. This exists so they get an explanation instead
// of a raw error string from a failed fetch. A page with sections for different permissions
// takes a list, and opens for any of them.
export default function RequirePermission({
  permission,
  children,
}: {
  permission: string | string[]
  children: ReactNode
}) {
  const { user } = useAuth()
  const any = typeof permission === 'string' ? [permission] : permission
  if (any.some((p) => canDo(user, p))) return <>{children}</>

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
          {any.map((p, i) => (
            <span key={p}>
              {i > 0 && ' or '}
              <span className="tag">{p}</span>
            </span>
          ))}
          . Your account has the <span className="tag">{user?.role ?? 'MEMBER'}</span> role. Ask an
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
