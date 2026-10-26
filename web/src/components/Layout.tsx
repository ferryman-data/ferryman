import { useEffect, useRef, useState } from 'react'
import { NavLink, Outlet } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import { useTheme } from '../theme'
import { useToast } from '../toast/ToastContext'

// Each section is offered to someone who may view it. There is no separate "navigate"
// permission: a section you can open but not read would be an empty page.
const NAV = [
  {
    to: '/',
    label: 'Overview',
    end: true,
    needs: null,
    d: 'M3.5 3.5h6v6h-6zM14.5 3.5h6v6h-6zM3.5 14.5h6v6h-6zM14.5 14.5h6v6h-6z',
  },
  { to: '/pipelines', label: 'Pipelines', end: false, needs: 'pipelines:view', d: 'M3 7h18M3 12h18M3 17h18' },
  {
    to: '/connections',
    label: 'Connections',
    end: false,
    needs: 'connections:view',
    d: 'M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0M2.5 12H9M15 12h6.5',
  },
  {
    to: '/runs',
    label: 'Runs',
    end: false,
    needs: 'runs:view',
    d: 'M12 7.5V12l3 2.5M20.5 12a8.5 8.5 0 1 1-17 0 8.5 8.5 0 0 1 17 0',
  },
  {
    to: '/admin/users',
    label: 'Users',
    end: false,
    needs: 'users:view',
    d: 'M9 8a3 3 0 1 0 6 0 3 3 0 1 0-6 0M5 19c0-3 3-5 7-5s7 2 7 5',
  },
  {
    to: '/admin/roles',
    label: 'Roles',
    end: false,
    needs: 'roles:view',
    d: 'M12 3.5 20 7v5.5c0 4.2-3.2 7.4-8 8.5-4.8-1.1-8-4.3-8-8.5V7z',
  },
  {
    to: '/admin/alerts',
    label: 'Alerts',
    end: false,
    needs: 'alerts:view',
    d: 'M6 16.5V11a6 6 0 1 1 12 0v5.5l1.5 2h-15zM10 21h4',
  },
  {
    to: '/admin/api-keys',
    label: 'API keys',
    end: false,
    needs: 'api_keys:view',
    d: 'M4 15a4 4 0 1 0 8 0 4 4 0 1 0-8 0M10.8 12.2 20 3M16.5 6.5 19 9M14 9l2 2',
  },
  {
    to: '/admin/audit',
    label: 'Audit log',
    end: false,
    needs: 'audit:view',
    d: 'M6.5 3.5h8l3 3v14h-11zM9.5 11h5M9.5 14.5h5',
  },
  // Its only use is renaming, so it is offered to whoever may rename it.
  {
    to: '/admin/organisation',
    label: 'Organisation',
    end: false,
    needs: 'organisation:update',
    d: 'M4.5 20.5v-14l7.5-3 7.5 3v14M4.5 20.5h15M9 9.5h1.5M13.5 9.5H15M9 13.5h1.5M13.5 13.5H15M10.5 20.5v-3h3v3',
  },
]

// Pure so the gating rule is testable without rendering the shell's two contexts. Hiding a
// link is cosmetic; the API refuses the call regardless.
export function navItemsFor(permissions: readonly string[] | undefined) {
  return NAV.filter((n) => n.needs === null || permissions?.includes(n.needs))
}

// The width at which the sidebar becomes a drawer; the same breakpoint as index.css.
const DRAWER_QUERY = '(max-width: 1023px)'

export default function Layout() {
  const { user, logout } = useAuth()
  const { theme, toggle } = useTheme()
  const toast = useToast()
  // The sidebar is a drawer only below DRAWER_QUERY (CSS); the state means nothing elsewhere.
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

  // Leaving drawer width with the drawer open would otherwise reopen it on the way back.
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const query = window.matchMedia(DRAWER_QUERY)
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
          {navItemsFor(user?.permissions).map((n, i) => (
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
