import { useEffect, useRef, useState } from 'react'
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
  // The sidebar is a drawer only at phone width (CSS); the state means nothing elsewhere.
  const [open, setOpen] = useState(false)
  const toggleRef = useRef<HTMLButtonElement>(null)
  const firstLink = useRef<HTMLAnchorElement>(null)
  const sidebarRef = useRef<HTMLElement>(null)

  useEffect(() => {
    if (open) firstLink.current?.focus()
  }, [open])

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false)
        toggleRef.current?.focus()
        return
      }
      if (e.key !== 'Tab') return
      // Focus loops through the button and the menu: with the page behind inert, Tab would
      // otherwise leave the document, and a reader would lose its place.
      const controls = [
        toggleRef.current,
        ...(sidebarRef.current?.querySelectorAll<HTMLElement>('a[href], button:not([disabled])') ?? []),
      ].filter((c): c is HTMLElement => c !== null)
      if (controls.length === 0) return
      const first = controls[0]
      const last = controls[controls.length - 1]
      const active = document.activeElement
      if (!controls.includes(active as HTMLElement)) {
        e.preventDefault()
        first.focus()
      } else if (e.shiftKey && active === first) {
        e.preventDefault()
        last.focus()
      } else if (!e.shiftKey && active === last) {
        e.preventDefault()
        first.focus()
      }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [open])

  // Leaving phone width with the drawer open would otherwise reopen it on the way back.
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const query = window.matchMedia('(max-width: 640px)')
    const onChange = (e: MediaQueryListEvent) => {
      if (!e.matches) setOpen(false)
    }
    query.addEventListener('change', onChange)
    return () => query.removeEventListener('change', onChange)
  }, [])

  // The session stays valid if the request failed, so say so rather than fail silently.
  const signOut = () =>
    logout().catch((e) => toast.error(`Sign out failed: ${e instanceof Error ? e.message : e}`))
  return (
    <div className="app">
      <a className="skip-link" href="#main" inert={open}>
        Skip to content
      </a>
      <header className="topbar">
        <div className="brand">DataRoute</div>
        <button
          ref={toggleRef}
          type="button"
          className="btn-icon menu-toggle"
          aria-label={open ? 'Close menu' : 'Open menu'}
          aria-expanded={open}
          aria-controls="sidebar"
          onClick={() => setOpen((o) => !o)}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true" className="menu-icon">
            <path d={open ? 'M6 6l12 12M18 6 6 18' : 'M4 7h16M4 12h16M4 17h16'} />
          </svg>
        </button>
      </header>
      {open && <div className="sidebar-backdrop" onClick={() => setOpen(false)} />}
      <aside ref={sidebarRef} id="sidebar" className={open ? 'sidebar open' : 'sidebar'}>
        <div className="brand">DataRoute</div>
        <nav>
          {navItemsFor(user?.role).map((n, i) => (
            <NavLink
              key={n.to}
              ref={i === 0 ? firstLink : undefined}
              to={n.to}
              end={n.end}
              onClick={() => setOpen(false)}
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
      <main className="content" id="main" tabIndex={-1} inert={open}>
        <Outlet />
      </main>
    </div>
  )
}
