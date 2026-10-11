import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import AdminUsers from './AdminUsers'
import { api, type User } from '../api/client'
import { ToastProvider } from '../toast/ToastContext'
import * as auth from '../auth/AuthContext'

afterEach(() => vi.restoreAllMocks())

const me: User = { id: 'u1', email: 'admin@x.dev', tenant_id: 't1', role: 'ADMIN' }
const other: User = { id: 'u2', email: 'member@x.dev', tenant_id: 't1', role: 'MEMBER' }

function renderPage(users: User[] = [me, other]) {
  vi.spyOn(auth, 'useAuth').mockReturnValue({
    user: me,
    loading: false,
    login: vi.fn(),
    logout: vi.fn(),
  } as never)
  const list = vi.spyOn(api, 'listUsers').mockResolvedValue(users)
  render(
    <ToastProvider>
      <AdminUsers />
    </ToastProvider>,
  )
  return list
}

describe('AdminUsers self-protection', () => {
  it('marks the current user and does not offer a role control for them', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByText('admin@x.dev')).toBeInTheDocument())
    // The server refuses self-role changes, so the control is not offered at all.
    expect(screen.queryByLabelText('Role for admin@x.dev')).toBeNull()
    expect(screen.getByLabelText('Role for member@x.dev')).toBeInTheDocument()
    expect(screen.getByText('· you')).toBeInTheDocument()
  })

  it('offers delete for others but not for yourself', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByText('member@x.dev')).toBeInTheDocument())
    expect(screen.getAllByText('Delete').length).toBe(1)
  })
})

describe('AdminUsers actions', () => {
  it('creates a user with the chosen role', async () => {
    renderPage([me])
    const create = vi.spyOn(api, 'createUser').mockResolvedValue(other)
    await waitFor(() => expect(screen.getByText('+ New user')).toBeInTheDocument())

    fireEvent.click(screen.getByText('+ New user'))
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'new@x.dev' } })
    fireEvent.change(screen.getByLabelText('Initial password'), { target: { value: 'password-1' } })
    fireEvent.click(screen.getByText('Create user'))

    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({ email: 'new@x.dev', password: 'password-1', role: 'MEMBER' }),
    )
  })

  it('will not submit an incomplete new user', async () => {
    renderPage([me])
    await waitFor(() => expect(screen.getByText('+ New user')).toBeInTheDocument())
    fireEvent.click(screen.getByText('+ New user'))
    expect(screen.getByText('Create user')).toBeDisabled()
  })

  it('will not submit a password the API would reject as too short', async () => {
    renderPage([me])
    await waitFor(() => expect(screen.getByText('+ New user')).toBeInTheDocument())
    fireEvent.click(screen.getByText('+ New user'))
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'new@x.dev' } })
    fireEvent.change(screen.getByLabelText('Initial password'), { target: { value: 'short' } })
    expect(screen.getByText('Create user')).toBeDisabled()
  })

  it('changes another user role', async () => {
    renderPage()
    const update = vi.spyOn(api, 'updateUser').mockResolvedValue({ ...other, role: 'ADMIN' })
    await waitFor(() => expect(screen.getByLabelText('Role for member@x.dev')).toBeInTheDocument())

    fireEvent.click(screen.getByLabelText('Role for member@x.dev'))
    await waitFor(() => expect(document.querySelectorAll('[role=option]').length).toBe(2))
    const adminOpt = [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
      (o) => o.textContent === 'ADMIN',
    )
    fireEvent.click(adminOpt as HTMLElement)

    await waitFor(() => expect(update).toHaveBeenCalledWith('u2', { role: 'ADMIN' }))
  })

  it('confirms before deleting another user', async () => {
    renderPage()
    const del = vi.spyOn(api, 'deleteUser').mockResolvedValue(undefined)
    await waitFor(() => expect(screen.getByText('member@x.dev')).toBeInTheDocument())

    fireEvent.click(screen.getByText('Delete'))
    expect(screen.getByText('Delete user')).toBeInTheDocument()
    expect(del).not.toHaveBeenCalled()

    fireEvent.click(screen.getAllByRole('button', { name: 'Delete' })[1])
    await waitFor(() => expect(del).toHaveBeenCalledWith('u2'))
  })

  it('surfaces a load failure', async () => {
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: me,
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
    } as never)
    vi.spyOn(api, 'listUsers').mockRejectedValue(new Error('403 Admin role required'))
    render(
      <ToastProvider>
        <AdminUsers />
      </ToastProvider>,
    )
    await waitFor(() => expect(screen.getByText(/Admin role required/)).toBeInTheDocument())
  })
})

describe('AdminUsers empty state', () => {
  it('does not claim there are no users when the load failed', async () => {
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: me, loading: false, login: vi.fn(), logout: vi.fn(),
    } as never)
    vi.spyOn(api, 'listUsers').mockRejectedValue(new Error('gateway timeout'))
    render(
      <ToastProvider>
        <AdminUsers />
      </ToastProvider>,
    )
    await waitFor(() => expect(screen.getByText(/gateway timeout/)).toBeInTheDocument())
    expect(screen.queryByText('No users')).toBeNull()
  })
})
