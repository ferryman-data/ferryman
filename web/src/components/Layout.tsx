import { NavLink, Outlet } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import { useTheme } from '../theme'
import { useToast } from '../toast/ToastContext'

const NAV = [
  {
    to: '/',
    label: 'Overview',
    end: true,
    d: 'M3.5 3.5h6v6h-6zM14.5 3.5h6v6h-6zM3.5 14.5h6v6h-6zM14.5 14.5h6v6h-6z',
  },
  { to: '/pipelines', label: 'Pipelines', end: false, d: 'M3 7h18M3 12h18M3 17h18' },
  {
    to: '/connections',
    label: 'Connections',
    end: false,
    d: 'M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0M2.5 12H9M15 12h6.5',
  },
  {
    to: '/runs',
    label: 'Runs',
    end: false,
    d: 'M12 7.5V12l3 2.5M20.5 12a8.5 8.5 0 1 1-17 0 8.5 8.5 0 0 1 17 0',
  },
]

// Rendered only for admins. The real enforcement is server-side (every /users call
// requires the admin role); hiding the link just avoids showing a dead end.
const ADMIN_NAV = {
  to: '/admin/users',
  label: 'Admin',
  end: false,
  d: 'M12 3.5 20 7v5.5c0 4.2-3.2 7.4-8 8.5-4.8-1.1-8-4.3-8-8.5V7z',
}

// Pure so the gating rule is testable without rendering the shell's two contexts.
export function navItemsFor(role: string | undefined) {
  return role === 'ADMIN' ? [...NAV, ADMIN_NAV] : NAV
}

export default function Layout() {
  const { user, logout } = useAuth()
  const { theme, toggle } = useTheme()
  const toast = useToast()
  // The session stays valid if the request failed, so say so rather than fail silently.
  const signOut = () =>
    logout().catch((e) => toast.error(`Sign out failed: ${e instanceof Error ? e.message : e}`))
  return (
    <div className="app">
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <aside className="sidebar">
        <div className="brand">DataRoute</div>
        <nav>
          {navItemsFor(user?.role).map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              end={n.end}
              className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}
            >
              <svg className="nav-icon" viewBox="0 0 24 24" aria-hidden="true">
                <path d={n.d} />
              </svg>
              <span>{n.label}</span>
            </NavLink>
          ))}
        </nav>
        <div className="sidebar-footer">
          <div className="who">
            {user?.tenant_name && <span className="tenant">{user.tenant_name}</span>}
            <span className="email">{user?.email}</span>
          </div>
          <button className="link" onClick={toggle}>
            {theme === 'dark' ? 'Light mode' : 'Dark mode'}
          </button>
          <button className="link" onClick={() => void signOut()}>
            Sign out
          </button>
        </div>
      </aside>
      <main className="content" id="main" tabIndex={-1}>
        <Outlet />
      </main>
    </div>
  )
}
