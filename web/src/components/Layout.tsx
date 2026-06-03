import { NavLink, Outlet } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import { useTheme } from '../theme'

const NAV = [
  { to: '/', label: 'Overview', end: true },
  { to: '/pipelines', label: 'Pipelines', end: false },
  { to: '/connections', label: 'Connections', end: false },
  { to: '/runs', label: 'Runs', end: false },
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
              {n.label}
            </NavLink>
          ))}
        </nav>
        <div className="sidebar-footer">
          <span className="email">{user?.email}</span>
          <button className="link" onClick={toggle}>
            {theme === 'dark' ? '☀ Light mode' : '🌙 Dark mode'}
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
