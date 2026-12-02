import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import RequirePermission from './RequirePermission'
import * as auth from '../auth/AuthContext'
import { signInAs } from '../test/signIn'

afterEach(() => vi.restoreAllMocks())

const renderGuard = (permission = 'users:view') =>
  render(
    <MemoryRouter>
      <RequirePermission permission={permission}>
        <p>secret</p>
      </RequirePermission>
    </MemoryRouter>,
  )

describe('RequirePermission', () => {
  it('renders the children for a user who holds the permission', () => {
    signInAs('ADMIN')
    renderGuard()
    expect(screen.getByText('secret')).toBeInTheDocument()
  })

  it('explains rather than showing the page to a user who does not', () => {
    signInAs('MEMBER')
    renderGuard('audit:view')
    expect(screen.queryByText('secret')).toBeNull()
    expect(screen.getByRole('heading', { level: 1, name: 'No access' })).toBeInTheDocument()
    expect(screen.getByText('audit:view')).toBeInTheDocument()
    expect(screen.getByText('MEMBER')).toBeInTheDocument()
  })

  it('names a custom role, never its id', () => {
    signInAs(['runs:view'], { role: '0b0e6a1c-4a55-4c7e-9a43-0f3f1f7a2b11', role_name: 'Viewer' })
    renderGuard('audit:view')
    expect(screen.getByText('Viewer')).toHaveClass('tag', 'word')
    expect(screen.queryByText(/0b0e6a1c/)).toBeNull()
  })

  it('goes by the permission, not the role name', () => {
    signInAs(['users:view'])
    renderGuard('users:view')
    expect(screen.getByText('secret')).toBeInTheDocument()
  })

  it('does not leak the page when nobody is signed in', () => {
    vi.spyOn(auth, 'useAuth').mockReturnValue({ user: null, loading: false } as never)
    renderGuard()
    expect(screen.queryByText('secret')).toBeNull()
    expect(screen.getByText('No access')).toBeInTheDocument()
  })

  it('opens for any one of several permissions, and names them all when it refuses', () => {
    signInAs(['cloud_credentials:view'])
    const { unmount } = render(
      <MemoryRouter>
        <RequirePermission permission={['organization:update', 'cloud_credentials:view']}>
          <p>secret page</p>
        </RequirePermission>
      </MemoryRouter>,
    )
    expect(screen.getByText('secret page')).toBeInTheDocument()
    unmount()
    signInAs(['runs:view'])
    render(
      <MemoryRouter>
        <RequirePermission permission={['organization:update', 'cloud_credentials:view']}>
          <p>secret page</p>
        </RequirePermission>
      </MemoryRouter>,
    )
    expect(screen.queryByText('secret page')).toBeNull()
    expect(screen.getByText('organization:update')).toBeInTheDocument()
    expect(screen.getByText('cloud_credentials:view')).toBeInTheDocument()
  })

  it('opens for all of several permissions only, and names them all, joined by "and"', () => {
    signInAs(['pipelines:view'])
    render(
      <MemoryRouter>
        <RequirePermission permission={{ all: ['connections:use', 'pipelines:view'] }}>
          <p>secret page</p>
        </RequirePermission>
      </MemoryRouter>,
    )
    expect(screen.queryByText('secret page')).toBeNull()
    expect(screen.getByText(/This page needs/)).toHaveTextContent(
      'This page needs connections:use and pipelines:view.',
    )
  })
})
