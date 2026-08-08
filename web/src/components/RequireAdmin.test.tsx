import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import RequireAdmin from './RequireAdmin'
import * as auth from '../auth/AuthContext'

const asUser = (role: string | null) =>
  vi.spyOn(auth, 'useAuth').mockReturnValue({
    user: role ? ({ id: 'u1', email: 'a@b.com', tenant_id: 't', role } as never) : null,
    loading: false,
    login: vi.fn(),
    logout: vi.fn(),
  } as never)

const renderGuard = () =>
  render(
    <MemoryRouter>
      <RequireAdmin>
        <p>secret</p>
      </RequireAdmin>
    </MemoryRouter>,
  )

describe('RequireAdmin', () => {
  it('renders the children for an admin', () => {
    asUser('ADMIN')
    renderGuard()
    expect(screen.getByText('secret')).toBeInTheDocument()
  })

  it('explains rather than showing the page to a member', () => {
    asUser('MEMBER')
    renderGuard()
    expect(screen.queryByText('secret')).toBeNull()
    expect(screen.getByText('Admins only')).toBeInTheDocument()
    expect(screen.getByText('MEMBER')).toBeInTheDocument()
  })

  it('does not leak the page when the role is missing', () => {
    asUser(null)
    renderGuard()
    expect(screen.queryByText('secret')).toBeNull()
    expect(screen.getByText('Admins only')).toBeInTheDocument()
  })
})
