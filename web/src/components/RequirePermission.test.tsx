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
})
