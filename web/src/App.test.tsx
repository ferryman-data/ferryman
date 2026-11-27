import { render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import App from './App'
import * as auth from './auth/AuthContext'
import { ToastProvider } from './toast/ToastContext'
import type { User } from './api/client'

afterEach(() => vi.restoreAllMocks())

import contract from './auth/permissions.contract.json'

const admin = {
  id: 'u1',
  email: 'a@b.com',
  tenant_id: 't1',
  role: 'ADMIN',
  permissions: contract.roles.ADMIN,
} as User
const member = { ...admin, role: 'MEMBER', permissions: contract.roles.MEMBER } as User

const mockAuth = (user: User | null, loading = false) =>
  vi.spyOn(auth, 'useAuth').mockReturnValue({
    user,
    loading,
    login: vi.fn(),
    logout: vi.fn(),
  } as never)

// The pages fetch on mount; stub the network so routing is what is under test.
vi.mock('./api/client', async (orig) => {
  const actual = await orig<typeof import('./api/client')>()
  const stub = new Proxy(
    {},
    {
      get: (_t, prop) => (prop === 'then' ? undefined : () => new Promise(() => {})), // never settles
    },
  )
  return { ...actual, api: stub }
})

// Same provider stack main.tsx mounts, minus AuthProvider (mocked per test).
const at = (path: string) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <ToastProvider>
        <App />
      </ToastProvider>
    </MemoryRouter>,
  )

describe('App routing', () => {
  it('shows the loading screen while the session is resolving', () => {
    mockAuth(null, true)
    at('/')
    expect(screen.getByText('Loading…')).toBeInTheDocument()
  })

  it('shows only the choice of organization to someone signed in who has yet to choose', () => {
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: null,
      choosing: [
        { id: 't1', name: 'Acme' },
        { id: 't2', name: 'Harbor' },
      ],
      loading: false,
    } as never)
    at('/pipelines')
    expect(screen.getByRole('heading', { name: 'Choose an organization' })).toBeInTheDocument()
    expect(screen.queryByRole('navigation')).toBeNull()
  })

  it('sends an anonymous visitor to login whatever the path', () => {
    mockAuth(null)
    at('/pipelines')
    expect(screen.getByText('Sign in')).toBeInTheDocument()
  })

  // 'Overview' and 'Users' appear in the sidebar nav as well as the page heading, so match
  // the heading specifically.
  it('renders the app shell for a signed-in user', async () => {
    mockAuth(admin)
    at('/')
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Overview' })).toBeInTheDocument())
    // Twice in the DOM (the top bar and the sidebar); CSS shows one at any width.
    expect(screen.getAllByText('Ferryman').length).toBeGreaterThan(0)
  })

  it('says an unknown path was not found, inside the shell, with a way home', async () => {
    // UX-30: an unknown path silently became the Overview, so a mistyped or stale link looked
    // like it had worked.
    mockAuth(admin)
    at('/nope/does-not-exist')
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Page not found' })).toBeInTheDocument())
    // Twice in the DOM (the top bar and the sidebar); CSS shows one at any width.
    expect(screen.getAllByText('Ferryman').length).toBeGreaterThan(0)
    expect(screen.getByRole('link', { name: 'Go to the overview' })).toHaveAttribute('href', '/')
  })

  it('gives every page one h1, its title', async () => {
    // UX-33: page titles were h2 and no page had an h1.
    mockAuth(admin)
    at('/pipelines')
    await waitFor(() =>
      expect(screen.getByRole('heading', { level: 1, name: 'Pipelines' })).toBeInTheDocument(),
    )
    expect(document.querySelectorAll('h1')).toHaveLength(1)
  })

  it('lets an admin reach the users page', async () => {
    mockAuth(admin)
    at('/admin/users')
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Users' })).toBeInTheDocument())
  })

  it('shows a member the guard instead of the users page', async () => {
    mockAuth(member)
    at('/admin/users')
    await waitFor(() => expect(screen.getByText('No access')).toBeInTheDocument())
    expect(screen.queryByText('New user')).toBeNull()
  })

  it.each([
    ['/admin/audit', 'audit:view'],
    ['/admin/roles', 'roles:view'],
    ['/admin/roles/new', 'roles:create'],
    ['/admin/roles/r1', 'roles:view'],
    ['/admin/api-keys/new', 'api_keys:create'],
    ['/admin/organization', 'organization:update'],
    ['/pipelines/new', 'pipelines:create'],
    ['/connections/new', 'connections:create'],
    ['/connections/c1/edit', 'connections:update'],
  ])('refuses %s to a user without %s', async (path, permission) => {
    mockAuth({ ...member, permissions: member.permissions.filter((p) => p !== permission) })
    at(path)
    await waitFor(() => expect(screen.getByText('No access')).toBeInTheDocument())
  })

  it('refuses the pipeline editor to a user who cannot update pipelines', async () => {
    mockAuth({ ...member, permissions: member.permissions.filter((p) => p !== 'pipelines:update') })
    at('/pipelines/p1/edit')
    await waitFor(() => expect(screen.getByText('No access')).toBeInTheDocument())
  })

  it('lets a user with only the audit permission read the audit log', async () => {
    mockAuth({ ...admin, permissions: ['audit:view'] })
    at('/admin/audit')
    await waitFor(() =>
      expect(screen.getByRole('heading', { level: 1, name: 'Audit log' })).toBeInTheDocument(),
    )
  })
})
