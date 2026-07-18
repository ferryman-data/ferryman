import { NavLink, Outlet } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import { useTheme } from '../theme'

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

export default function Layout() {
  const { user, logout } = useAuth()
  const { theme, toggle } = useTheme()
  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">DataRoute</div>
        <nav>
          {NAV.map((n) => (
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
          <span className="email">{user?.email}</span>
          <button className="link" onClick={toggle}>
            {theme === 'dark' ? 'Light mode' : 'Dark mode'}
          </button>
          <button className="link" onClick={() => void logout()}>
            Sign out
          </button>
        </div>
      </aside>
      <main className="content">
        <Outlet />
      </main>
    </div>
  )
}
