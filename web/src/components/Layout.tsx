import { useEffect, useId, useRef, useState } from 'react'
import { NavLink, Outlet, useLocation } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import { meetsNeed, type PermissionNeed } from '../auth/permissions'
import { useTheme } from '../theme'
import { loadDensity } from '../lib/density'
import { loadSidebar, useSidebarCollapsed } from '../lib/sidebar'
import { useMarkSlide } from '../lib/useMarkSlide'
import { useMatches } from '../lib/useMatches'
import { useToast } from '../toast/ToastContext'
import BrandMark from './BrandMark'
import ChangePasswordDialog from './ChangePasswordDialog'
import Tooltip, { FullText } from './Tooltip'

// The headings the menu groups its links under, in order. Overview stands above them, under none.
const SECTIONS = ['Data', 'Monitoring', 'Access', 'Settings'] as const

type Section = (typeof SECTIONS)[number]

type NavItem = {
  to: string
  label: string
  end: boolean
  needs: PermissionNeed | null
  section: Section | null
  d: string
}

// Each page is offered to someone who may view it. There is no separate "navigate" permission:
// a page you can open but not read would be empty.
const NAV: NavItem[] = [
  {
    to: '/',
    label: 'Overview',
    end: true,
    needs: null,
    section: null,
    d: 'M3.5 3.5h6v6h-6zM14.5 3.5h6v6h-6zM3.5 14.5h6v6h-6zM14.5 14.5h6v6h-6z',
  },
  {
    to: '/pipelines',
    label: 'Pipelines',
    end: false,
    needs: 'pipelines:view',
    section: 'Data',
    d: 'M3 7h18M3 12h18M3 17h18',
  },
  {
    to: '/connections',
    label: 'Connections',
    end: false,
    needs: 'connections:view',
    section: 'Data',
    d: 'M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0M2.5 12H9M15 12h6.5',
  },
  {
    to: '/runs',
    label: 'Runs',
    end: false,
    needs: 'runs:view',
    section: 'Data',
    d: 'M12 7.5V12l3 2.5M20.5 12a8.5 8.5 0 1 1-17 0 8.5 8.5 0 0 1 17 0',
  },
  // The tables pipelines write (#449): read from the pipelines, and described through the
  // connections, so for whoever may do both.
  {
    to: '/catalog',
    label: 'Catalog',
    end: false,
    needs: { all: ['connections:use', 'pipelines:view'] },
    section: 'Data',
    d: 'M4 6.5c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6.5v11c0 1.7 3.6 3 8 3s8-1.3 8-3v-11M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3',
  },
  // Rows moved by each pipeline: pipelines:view implies runs:view, which the route also asks for.
  {
    to: '/flow',
    label: 'Data flow',
    end: false,
    needs: 'pipelines:view',
    section: 'Monitoring',
    d: 'M3.5 6.5H8c4.5 0 3.5 11 8 11h4.5M3.5 17.5H8c4.5 0 3.5-11 8-11h4.5',
  },
  {
    to: '/admin/alerts',
    label: 'Alerts',
    end: false,
    needs: 'alerts:view',
    section: 'Monitoring',
    d: 'M6 16.5V11a6 6 0 1 1 12 0v5.5l1.5 2h-15zM10 21h4',
  },
  {
    to: '/admin/audit',
    label: 'Audit log',
    end: false,
    needs: 'audit:view',
    section: 'Monitoring',
    d: 'M6.5 3.5h8l3 3v14h-11zM9.5 11h5M9.5 14.5h5',
  },
  {
    to: '/admin/users',
    label: 'Users',
    end: false,
    needs: 'users:view',
    section: 'Access',
    d: 'M9 8a3 3 0 1 0 6 0 3 3 0 1 0-6 0M5 19c0-3 3-5 7-5s7 2 7 5',
  },
  {
    to: '/admin/roles',
    label: 'Roles',
    end: false,
    needs: 'roles:view',
    section: 'Access',
    d: 'M12 3.5 20 7v5.5c0 4.2-3.2 7.4-8 8.5-4.8-1.1-8-4.3-8-8.5V7z',
  },
  {
    to: '/admin/api-keys',
    label: 'API keys',
    end: false,
    needs: 'api_keys:view',
    section: 'Access',
    d: 'M4 15a4 4 0 1 0 8 0 4 4 0 1 0-8 0M10.8 12.2 20 3M16.5 6.5 19 9M14 9l2 2',
  },
  // Its name and its cloud credentials: offered to whoever may rename it or see them.
  {
    to: '/admin/organization',
    label: 'Organization',
    end: false,
    needs: ['organization:update', 'cloud_credentials:view'],
    section: 'Settings',
    d: 'M4.5 20.5v-14l7.5-3 7.5 3v14M4.5 20.5h15M9 9.5h1.5M13.5 9.5H15M9 13.5h1.5M13.5 13.5H15M10.5 20.5v-3h3v3',
  },
]

// Pure so the gating rule is testable without rendering the shell's two contexts. Hiding a
// link is cosmetic; the API refuses the call regardless.
export function navItemsFor(permissions: readonly string[] | undefined) {
  return NAV.filter((n) => n.needs === null || meetsNeed(permissions, n.needs))
}

// A page's title, for the tab, the history and a screen reader: the section the path is in, then
// the product. Every page was titled "Ferryman" alone (WCAG 2.4.2). The longest link the path
// starts with names it, so /pipelines/new is Pipelines.
function pageTitle(pathname: string) {
  const section = NAV.filter((n) =>
    n.to === '/' ? pathname === '/' : (pathname + '/').startsWith(n.to + '/'),
  )
    .sort((a, b) => b.to.length - a.to.length)
    .at(0)
  return section ? `${section.label} · Ferryman` : 'Ferryman'
}

// The menu as it is shown: the links someone may see, grouped by section. A section none of whose
// links they may see is left out, heading and all, so it never names pages they can't open.
export function navSectionsFor(permissions: readonly string[] | undefined) {
  const items = navItemsFor(permissions)
  return [null, ...SECTIONS]
    .map((name) => ({ name, items: items.filter((n) => n.section === name) }))
    .filter((s) => s.items.length > 0)
}

// The width at which the sidebar becomes a drawer; the same breakpoint as index.css.
const DRAWER_QUERY = '(width < 1024px)'
// Between the drawer and 1280px the sidebar is a rail of icons, so a table keeps the width it has
// at 1280; the same breakpoint as index.css.
const RAIL_QUERY = '(1024px <= width < 1280px)'

// Under it every animation and transition is stopped (index.css), so a fold has no slide to wait for.
const REDUCED_MOTION = '(prefers-reduced-motion: reduce)'

const SIGN_OUT_ICON = 'M10 4.5H5.5v15H10M14 8l4 4-4 4M18 12H9'
const PASSWORD_ICON = 'M8 11V8a4 4 0 1 1 8 0v3M5.5 11h13v9.5h-13zM12 15v2'
const LIGHT_ICON =
  'M12 2.5V4M12 20v1.5M2.5 12H4M20 12h1.5M5.3 5.3l1.1 1.1M17.6 17.6l1.1 1.1M5.3 18.7l1.1-1.1M17.6 6.4l1.1-1.1M8 12a4 4 0 1 0 8 0 4 4 0 1 0-8 0'
const DARK_ICON = 'M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z'

export default function Layout() {
  const { user, logout } = useAuth()
  const { theme, toggle } = useTheme()
  const toast = useToast()
  const { pathname } = useLocation()
  // The sidebar is a drawer only below DRAWER_QUERY (CSS); the state means nothing elsewhere.
  const [open, setOpen] = useState(false)
  // Any change of page closes it, the browser's Back included: only a link's click did, and Back
  // changed the page behind an open drawer, still inert. Closed as the new path renders (state
  // adjusted during render, not in an effect), and for good: kept as "open on this path", it
  // opened again by itself when Forward came back to the path.
  const [shownPath, setShownPath] = useState(pathname)
  if (shownPath !== pathname) {
    setShownPath(pathname)
    setOpen(false)
  }
  // Set by a menu link's click: where it leads, and from where. That page takes focus.
  const fromMenu = useRef<{ to: string; from: string } | null>(null)
  const [changingPassword, setChangingPassword] = useState(false)
  const toggleRef = useRef<HTMLButtonElement>(null)
  const firstLink = useRef<HTMLAnchorElement>(null)
  const sidebarRef = useRef<HTMLElement>(null)
  // In the rail a link is only its icon: its name shows beside it, on hover and keyboard focus.
  // The rail is the sidebar between the drawer and 1280px, and from 1280px whenever the user has
  // folded it with the edge handle; the class `rail` is what index.css styles it by.
  const drawer = useMatches(DRAWER_QUERY)
  const autoRail = useMatches(RAIL_QUERY)
  const { collapsed, choose: setCollapsed } = useSidebarCollapsed()
  const rail = !drawer && (autoRail || collapsed)
  // Only where the sidebar is open by default: below 1280px it is a rail or a drawer already.
  const canCollapse = !drawer && !autoRail
  // A fold from the handle slides (index.css, .sidebar.folding): the width moves, and the rail's
  // own layout (`railShown`) waits until a fold into it has finished sliding, so the full
  // sidebar is cut by its moving edge rather than laid out again mid-slide; an unfold drops it
  // at once. Anything else that changes the rail (a resize, a reload) is a change of layout, not
  // a move, and is instant.
  const [folding, setFolding] = useState(false)
  const [railShown, setRailShown] = useState(rail)
  if (folding && !canCollapse) setFolding(false)
  if (!folding && railShown !== rail) setRailShown(rail)
  const fold = () => {
    const next = !collapsed
    if (typeof window.matchMedia !== 'function' || !window.matchMedia(REDUCED_MOTION).matches) {
      setFolding(true)
    }
    if (!next) setRailShown(false)
    setCollapsed(next)
  }
  // Not "menu": the drawer's own button is "Open menu", and the two must never share a name.
  const collapseLabel = rail ? 'Expand sidebar' : 'Collapse sidebar'
  const navId = useId()
  // The marker moves to the new page's link (index.css, .nav-mark).
  const navRef = useMarkSlide<HTMLElement>(pathname)
  const themeLabel = theme === 'dark' ? 'Light mode' : 'Dark mode'

  useEffect(() => {
    if (open) firstLink.current?.focus()
  }, [open])

  useEffect(() => {
    document.title = pageTitle(pathname)
  }, [pathname])
  // The signed-in user's row density on every table; signed out, the next user starts from theirs.
  // The same goes for whether the sidebar is folded.
  useEffect(() => {
    loadDensity(user?.id ?? null)
    loadSidebar(user?.id ?? null)
    return () => {
      loadDensity(null)
      loadSidebar(null)
    }
  }, [user?.id])
  // Signed out, the shell is gone and the sign-in form shows on the same path: without this it
  // kept the title of the section last open.
  useEffect(
    () => () => {
      document.title = 'Ferryman'
    },
    [],
  )

  // A page chosen from the menu takes focus, on main: focus stayed on the link, which in the
  // drawer is hidden once it closes, so it fell to the document and nothing said a page had
  // opened. Only once that page is the one shown: the router renders it in a transition, after
  // the drawer has closed, and focusing then would be on the page being left. And after the
  // drawer has closed, since main is inert while it is open.
  useEffect(() => {
    const pending = fromMenu.current
    if (!pending || open) return
    if (pathname === pending.to) {
      fromMenu.current = null
      document.getElementById('main')?.focus()
    } else if (pathname !== pending.from) {
      // It led somewhere else (a redirect): nothing is owed to a later visit to that path.
      fromMenu.current = null
    }
  }, [pathname, open])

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

  // From the drawer, close it first: its Tab trap would pull focus out of the dialog. The dialog
  // then hands focus back to the menu button, which stays on screen.
  const changePassword = () => {
    if (open) {
      setOpen(false)
      toggleRef.current?.focus()
    }
    setChangingPassword(true)
  }

  // The session stays valid if the request failed, so say so rather than fail silently.
  const signOut = () =>
    logout().catch((e) => toast.error(`Sign out failed: ${e instanceof Error ? e.message : e}`))
  return (
    <div className="app">
      {/* The water behind the pages (index.css, .app-waves): decoration, fixed to the window's foot. */}
      <svg className="app-waves" viewBox="0 0 1440 320" preserveAspectRatio="none" aria-hidden="true">
        <path
          className="wave-1"
          d="M0,120 C240,60 480,180 720,120 C960,60 1200,180 1440,110 L1440,320 L0,320 Z"
        />
        <path
          className="wave-2"
          d="M0,200 C200,150 420,250 720,205 C1020,160 1240,255 1440,200 L1440,320 L0,320 Z"
        />
        <path className="crest" d="M0,200 C200,150 420,250 720,205 C1020,160 1240,255 1440,200" />
      </svg>
      <a className="skip-link" href="#main" inert={open}>
        Skip to content
      </a>
      <header className="topbar">
        <div className="brand">
          <BrandMark size={20} />
          Ferryman
        </div>
        <button
          ref={toggleRef}
          type="button"
          className="btn-icon"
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
      {/* The shell holds the sidebar's place in the page (sticky, in from the window's edge) and
          carries the handle that straddles its right edge, which the sidebar's own overflow
          would cut. In the drawer it is no box at all. */}
      <div className="sidebar-shell">
        <aside
          ref={sidebarRef}
          id="sidebar"
          className={['sidebar', open && 'open', rail && 'narrow', railShown && 'rail', folding && 'folding']
            .filter(Boolean)
            .join(' ')}
          onTransitionEnd={(e) => {
            if (e.target === e.currentTarget && e.propertyName === 'width') setFolding(false)
          }}
        >
          <div className="brand">
            <BrandMark size={20} />
            <span className="brand-name">Ferryman</span>
          </div>
          <nav ref={navRef}>
            {/* The one marker of the page's link, placed and moved by useMarkSlide. */}
            <span className="nav-mark" aria-hidden="true" />
            {navSectionsFor(user?.permissions).map((section, si) => {
              // Each section is a list named by its heading, which the rail hides but keeps.
              const headingId = section.name && `${navId}-${section.name.toLowerCase()}`
              return (
                <div key={section.name ?? ''} className="nav-section">
                  {headingId && (
                    <div id={headingId} className="nav-heading">
                      {section.name}
                    </div>
                  )}
                  <ul aria-labelledby={headingId ?? undefined}>
                    {section.items.map((n, i) => {
                      const link = (
                        <NavLink
                          ref={si === 0 && i === 0 ? firstLink : undefined}
                          to={n.to}
                          end={n.end}
                          onClick={() => {
                            fromMenu.current = { to: n.to, from: pathname }
                            setOpen(false)
                          }}
                          className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}
                        >
                          <svg className="nav-icon" viewBox="0 0 24 24" aria-hidden="true">
                            <path d={n.d} />
                          </svg>
                          <span className="nav-label">{n.label}</span>
                        </NavLink>
                      )
                      return (
                        <li key={n.to}>
                          {railShown ? (
                            <Tooltip text={n.label} side="right" names>
                              {link}
                            </Tooltip>
                          ) : (
                            link
                          )}
                        </li>
                      )
                    })}
                  </ul>
                </div>
              )
            })}
          </nav>
          <div className="sidebar-footer">
            <div className="who">
              {user?.tenant_name && <span className="tenant">{user.tenant_name}</span>}
              <FullText text={user?.email ?? ''}>
                <span className="email">{user?.email}</span>
              </FullText>
            </div>
            {railShown ? (
              <>
                <Tooltip text={themeLabel} side="right" names>
                  <button type="button" className="btn-icon" aria-label={themeLabel} onClick={toggle}>
                    <svg viewBox="0 0 24 24" aria-hidden="true">
                      <path d={theme === 'dark' ? LIGHT_ICON : DARK_ICON} />
                    </svg>
                  </button>
                </Tooltip>
                <Tooltip text="Change password" side="right" names>
                  <button
                    type="button"
                    className="btn-icon"
                    aria-label="Change password"
                    onClick={changePassword}
                  >
                    <svg viewBox="0 0 24 24" aria-hidden="true">
                      <path d={PASSWORD_ICON} />
                    </svg>
                  </button>
                </Tooltip>
                <Tooltip text="Sign out" side="right" names>
                  <button
                    type="button"
                    className="btn-icon"
                    aria-label="Sign out"
                    onClick={() => void signOut()}
                  >
                    <svg viewBox="0 0 24 24" aria-hidden="true">
                      <path d={SIGN_OUT_ICON} />
                    </svg>
                  </button>
                </Tooltip>
              </>
            ) : (
              <>
                <button className="link" onClick={toggle}>
                  {themeLabel}
                </button>
                <button className="link" onClick={changePassword}>
                  Change password
                </button>
                <button className="link" onClick={() => void signOut()}>
                  Sign out
                </button>
              </>
            )}
            {/* Which build this is, for a bug report or after an upgrade: the API's own answer
              (/me), so the SPA holds no copy of the version. */}
            {user?.version && <span className="version">Ferryman {user.version}</span>}
          </div>
        </aside>
        {canCollapse && (
          <Tooltip text={collapseLabel} side="right">
            <button
              type="button"
              className="sidebar-handle"
              aria-label={collapseLabel}
              aria-expanded={!rail}
              aria-controls="sidebar"
              onClick={fold}
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d={rail ? 'M9.5 6l6 6-6 6' : 'M14.5 6l-6 6 6 6'} />
              </svg>
            </button>
          </Tooltip>
        )}
      </div>
      <main className="content" id="main" tabIndex={-1} inert={open}>
        {/* Keyed by the path, so each page fades in as it arrives (index.css, .page-enter). A
            change of search parameters (a filter, a wizard step) is the same page and doesn't. */}
        <div key={pathname} className="page-enter">
          <Outlet />
        </div>
      </main>
      {changingPassword && <ChangePasswordDialog onClose={() => setChangingPassword(false)} />}
    </div>
  )
}
