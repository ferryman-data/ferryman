import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'

// Cosmetic only. The API is the boundary — every /users call requires the admin role, and a
// member who reaches this route by typing the URL would get a 403 regardless. This exists so
// they get an explanation instead of a raw error string from a failed fetch.
export default function RequireAdmin({ children }: { children: ReactNode }) {
  const { user } = useAuth()
  if (user?.role === 'ADMIN') return <>{children}</>

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h2>Admins only</h2>
          <span className="subtitle">This area manages users and roles for the tenant.</span>
        </div>
      </div>
      <div className="card">
        <p className="muted">
          Your account has the <span className="tag">{user?.role ?? 'MEMBER'}</span> role. Ask an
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
