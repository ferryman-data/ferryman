import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import AdminUsers from './AdminUsers'
import { api, type User } from '../api/client'
import { ToastProvider } from '../toast/ToastContext'
import contract from '../auth/permissions.contract.json'
import * as auth from '../auth/AuthContext'

afterEach(() => vi.restoreAllMocks())

const me: User = {
  id: 'u1',
  email: 'admin@x.dev',
  tenant_id: 't1',
  role: 'ADMIN',
  permissions: contract.roles.ADMIN,
}
const other: User = {
  id: 'u2',
  email: 'member@x.dev',
  tenant_id: 't1',
  role: 'MEMBER',
  permissions: contract.roles.MEMBER,
}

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

  it('scrolls the table inside its own wrapper', async () => {
    // UX-17: without a wrapper a wide table scrolled the whole content pane sideways at 375px.
    renderPage()
    await waitFor(() => expect(screen.getByText('admin@x.dev')).toBeInTheDocument())
    expect(document.querySelector('table.grid')?.parentElement).toHaveClass('table-scroll')
  })

  it('offers delete for others but not for yourself', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByText('member@x.dev')).toBeInTheDocument())
    // UX-26: delete was a red text link here and an icon button everywhere else.
    expect(screen.getByRole('button', { name: 'Delete member@x.dev' })).toHaveClass('btn-icon', 'danger')
    expect(screen.queryByRole('button', { name: 'Delete admin@x.dev' })).toBeNull()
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

  it('creates through a real form submit, so the primary style applies', async () => {
    // UX-02: "Create user" was a type="button" and rendered as an unstyled browser button.
    renderPage([me])
    await waitFor(() => expect(screen.getByText('+ New user')).toBeInTheDocument())
    fireEvent.click(screen.getByText('+ New user'))
    const button = screen.getByRole('button', { name: 'Create user' })
    expect(button).toHaveAttribute('type', 'submit')
    expect(button.closest('form')).not.toBeNull()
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
      (o) => o.textContent === 'Admin',
    )
    fireEvent.click(adminOpt as HTMLElement)

    await waitFor(() => expect(update).toHaveBeenCalledWith('u2', { role: 'ADMIN' }))
  })

  it('names roles in sentence case, not as enums', async () => {
    // UX-25: the role select and the self tag showed ADMIN / MEMBER.
    renderPage()
    await waitFor(() => expect(screen.getByText('admin@x.dev')).toBeInTheDocument())
    expect(screen.getByText('Admin', { selector: '.tag' })).toBeInTheDocument()
    expect(screen.queryByText('ADMIN')).toBeNull()
    expect(screen.queryByText('MEMBER')).toBeNull()
  })

  it('confirms before deleting another user', async () => {
    renderPage()
    const del = vi.spyOn(api, 'deleteUser').mockResolvedValue(undefined)
    await waitFor(() => expect(screen.getByText('member@x.dev')).toBeInTheDocument())

    fireEvent.click(screen.getByRole('button', { name: 'Delete member@x.dev' }))
    expect(screen.getByText('Delete user')).toBeInTheDocument()
    expect(del).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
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

describe('AdminUsers password reset', () => {
  // L-28: window.prompt showed the password in plain text with no confirmation, so a typo
  // locked the user out.
  const open = async () => {
    renderPage()
    await waitFor(() => expect(screen.getAllByText('Reset password').length).toBeGreaterThan(0))
    fireEvent.click(screen.getAllByText('Reset password')[1])
  }

  it('asks twice, masked, and only accepts a matching password the API would take', async () => {
    const prompt = vi.spyOn(window, 'prompt')
    const update = vi.spyOn(api, 'updateUser').mockResolvedValue(other)
    await open()
    expect(prompt).not.toHaveBeenCalled()
    const first = screen.getByLabelText('New password')
    const again = screen.getByLabelText('Confirm new password')
    expect(first).toHaveAttribute('type', 'password')
    const confirm = within(screen.getByRole('dialog')).getByRole('button', { name: 'Reset password' })
    fireEvent.change(first, { target: { value: 'new-password' } })
    fireEvent.change(again, { target: { value: 'new-passwerd' } })
    expect(confirm).toBeDisabled()
    expect(screen.getByText(/don't match/)).toBeInTheDocument()
    fireEvent.change(again, { target: { value: 'new-password' } })
    fireEvent.click(confirm)
    await waitFor(() => expect(update).toHaveBeenCalledWith('u2', { password: 'new-password' }))
  })

  it('keeps the dialog open with the reason when the reset fails', async () => {
    vi.spyOn(api, 'updateUser').mockRejectedValue(new Error('password: too short'))
    await open()
    fireEvent.change(screen.getByLabelText('New password'), { target: { value: 'new-password' } })
    fireEvent.change(screen.getByLabelText('Confirm new password'), {
      target: { value: 'new-password' },
    })
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Reset password' }))
    expect(await screen.findByText('password: too short')).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })
})
