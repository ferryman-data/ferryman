import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import AdminUsers from './AdminUsers'
import { api, ApiError, type Role, type User } from '../api/client'
import { expectCardLabels } from '../test/cards'
import { ToastProvider } from '../toast/ToastContext'
import contract from '../auth/permissions.contract.json'
import * as auth from '../auth/AuthContext'

afterEach(() => vi.restoreAllMocks())

const me: User = {
  id: 'u1',
  email: 'admin@x.dev',
  tenant_id: 't1',
  role: 'ADMIN',
  role_name: 'Admin',
  permissions: contract.roles.ADMIN,
  tenant_name: 'Acme',
  organizations: [],
  theme: null,
  version: '0.0.0',
}
const other: User = {
  id: 'u2',
  email: 'member@x.dev',
  tenant_id: 't1',
  role: 'MEMBER',
  role_name: 'Member',
  permissions: contract.roles.MEMBER,
  tenant_name: 'Acme',
  organizations: [],
  theme: null,
  version: '0.0.0',
}

const roleRow = (id: string, name: string, permissions: string[], builtin = true): Role => ({
  id,
  name,
  description: null,
  builtin,
  permissions,
  user_count: 0,
})
const adminRole = roleRow('ADMIN', 'Admin', contract.roles.ADMIN)
const memberRole = roleRow('MEMBER', 'Member', contract.roles.MEMBER)

function renderPage(users: User[] = [me, other], viewer: User = me, roles: Role[] = [adminRole, memberRole]) {
  vi.spyOn(auth, 'useAuth').mockReturnValue({
    user: viewer,
    loading: false,
    login: vi.fn(),
    logout: vi.fn(),
  } as never)
  vi.spyOn(api, 'listRoles').mockResolvedValue(roles)
  vi.spyOn(api, 'listApiKeys').mockResolvedValue([])
  const list = vi.spyOn(api, 'listUsers').mockResolvedValue(users)
  render(
    <MemoryRouter>
      <ToastProvider>
        <AdminUsers />
      </ToastProvider>
    </MemoryRouter>,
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

  it('offers no reset of your own password, which Change password does with the current one', async () => {
    renderPage()
    const mine = (await screen.findByText('admin@x.dev')).closest('tr')!
    const theirs = screen.getByText('member@x.dev').closest('tr')!
    expect(within(mine).queryByRole('button', { name: /^Reset password for/ })).toBeNull()
    expect(
      within(theirs).getByRole('button', { name: 'Reset password for member@x.dev' }),
    ).toBeInTheDocument()
    expect(mine.querySelector('.row-actions')!.children).toHaveLength(1)
    expect(mine.querySelector('.action-slot')).toHaveAttribute('aria-hidden', 'true')
    expect(theirs.querySelector('.action-slot')).toBeNull()
  })

  it('scrolls the table inside its own wrapper', async () => {
    // UX-17: without a wrapper a wide table scrolled the whole content pane sideways at 375px.
    renderPage()
    await waitFor(() => expect(screen.getByText('admin@x.dev')).toBeInTheDocument())
    expect(document.querySelector('table.grid')?.parentElement).toHaveClass('table-scroll')
  })

  it('names each cell after its column, for the stacked cards a phone shows', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByText('admin@x.dev')).toBeInTheDocument())
    expectCardLabels(document.querySelector('table.grid')!)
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
    const create = vi.spyOn(api, 'createUser').mockResolvedValue({ ...other, existing: false })
    await waitFor(() => expect(screen.getByText('New user')).toBeInTheDocument())

    fireEvent.click(screen.getByText('New user'))
    fireEvent.change(screen.getByLabelText('Email *'), { target: { value: 'new@x.dev' } })
    fireEvent.change(screen.getByLabelText('Initial password *'), { target: { value: 'password-1' } })
    fireEvent.change(screen.getByLabelText('Confirm initial password *'), { target: { value: 'password-1' } })
    fireEvent.click(screen.getByText('Create user'))

    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({ email: 'new@x.dev', password: 'password-1', role: 'MEMBER' }),
    )
  })

  it('creates through a real form submit, so the primary style applies', async () => {
    // UX-02: "Create user" was a type="button" and rendered as an unstyled browser button.
    renderPage([me])
    await waitFor(() => expect(screen.getByText('New user')).toBeInTheDocument())
    fireEvent.click(screen.getByText('New user'))
    const button = screen.getByRole('button', { name: 'Create user' })
    expect(button).toHaveAttribute('type', 'submit')
    expect(button.closest('form')).not.toBeNull()
  })

  it('creates in a dialog, which keeps what was typed when the server refuses it', async () => {
    renderPage([me])
    vi.spyOn(api, 'createUser').mockRejectedValue(new ApiError(409, 'Email already registered'))
    await waitFor(() => expect(screen.getByText('New user')).toBeInTheDocument())
    fireEvent.click(screen.getByText('New user'))
    const dialog = screen.getByRole('dialog', { name: 'New user' })
    fireEvent.change(within(dialog).getByLabelText('Email *'), { target: { value: 'taken@x.dev' } })
    fireEvent.change(within(dialog).getByLabelText('Initial password *'), { target: { value: 'password-1' } })
    fireEvent.change(within(dialog).getByLabelText('Confirm initial password *'), {
      target: { value: 'password-1' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create user' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Email already registered')
    expect(within(dialog).getByLabelText('Email *')).toHaveValue('taken@x.dev')
  })

  it('closes only the role list on Escape, not the dialog with what was typed', async () => {
    renderPage([me])
    await waitFor(() => expect(screen.getByText('New user')).toBeInTheDocument())
    fireEvent.click(screen.getByText('New user'))
    const dialog = screen.getByRole('dialog', { name: 'New user' })
    const trigger = within(dialog).getByRole('combobox', { name: 'Role' })
    fireEvent.click(trigger)
    expect(screen.getByRole('listbox')).toBeInTheDocument()
    fireEvent.keyDown(trigger, { key: 'Escape' })
    expect(screen.queryByRole('listbox')).toBeNull()
    expect(screen.getByRole('dialog', { name: 'New user' })).toBeInTheDocument()
  })

  it('will not submit an incomplete new user', async () => {
    renderPage([me])
    await waitFor(() => expect(screen.getByText('New user')).toBeInTheDocument())
    fireEvent.click(screen.getByText('New user'))
    expect(screen.getByText('Create user')).toBeDisabled()
  })

  it('will not submit a password the API would reject as too short', async () => {
    renderPage([me])
    await waitFor(() => expect(screen.getByText('New user')).toBeInTheDocument())
    fireEvent.click(screen.getByText('New user'))
    fireEvent.change(screen.getByLabelText('Email *'), { target: { value: 'new@x.dev' } })
    fireEvent.change(screen.getByLabelText('Initial password *'), { target: { value: 'short' } })
    fireEvent.change(screen.getByLabelText('Confirm initial password *'), { target: { value: 'short' } })
    expect(screen.getByText('Create user')).toBeDisabled()
  })

  it("will not submit an initial password its confirmation doesn't match", async () => {
    // #143: Reset password asked for it twice; the first one, at creation, didn't.
    renderPage([me])
    await waitFor(() => expect(screen.getByText('New user')).toBeInTheDocument())
    fireEvent.click(screen.getByText('New user'))
    fireEvent.change(screen.getByLabelText('Email *'), { target: { value: 'new@x.dev' } })
    fireEvent.change(screen.getByLabelText('Initial password *'), { target: { value: 'password-1' } })
    fireEvent.change(screen.getByLabelText('Confirm initial password *'), { target: { value: 'password-2' } })
    expect(screen.getByText('Create user')).toBeDisabled()
    expect(screen.getByText("The passwords don't match.")).toBeInTheDocument()
    expect(screen.getByLabelText('Email *')).toHaveAttribute('maxLength', '320')
  })

  it('changes another user role', async () => {
    renderPage()
    const setRole = vi
      .spyOn(api, 'setUserRole')
      .mockResolvedValue({ ...other, role: 'ADMIN', role_name: 'Admin' })
    await waitFor(() => expect(screen.getByLabelText('Role for member@x.dev')).toBeInTheDocument())

    fireEvent.click(screen.getByLabelText('Role for member@x.dev'))
    await waitFor(() => expect(document.querySelectorAll('[role=option]').length).toBe(2))
    const adminOpt = [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
      (o) => o.textContent === 'Admin',
    )
    fireEvent.click(adminOpt as HTMLElement)

    // Asked first: the choice alone used to save, so a stray click changed someone's access.
    const dialog = screen.getByRole('dialog', { name: 'Change role' })
    expect(dialog).toHaveTextContent('member@x.dev becomes Admin, where they were Member.')
    expect(setRole).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Change role' }))
    await waitFor(() => expect(setRole).toHaveBeenCalledWith('u2', 'ADMIN'))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('leaves the role as it was when the change is canceled, and keeps a refusal in the dialog', async () => {
    renderPage()
    const setRole = vi
      .spyOn(api, 'setUserRole')
      .mockRejectedValue(new Error('That role allows more than yours'))
    const select = await screen.findByLabelText('Role for member@x.dev')
    const choose = () => {
      fireEvent.click(select)
      fireEvent.click(
        [...document.querySelectorAll<HTMLElement>('[role=option]')].find((o) => o.textContent === 'Admin')!,
      )
    }
    choose()
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' }))
    expect(setRole).not.toHaveBeenCalled()
    expect(select).toHaveTextContent('Member')

    choose()
    const dialog = screen.getByRole('dialog', { name: 'Change role' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Change role' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('That role allows more than yours')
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
    expect(screen.getByRole('dialog', { name: 'Delete user' })).toBeInTheDocument()
    expect(del).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(del).toHaveBeenCalledWith('u2'))
  })

  // A refusal stays in the dialog, as a pipeline delete's: it closed first and toasted.
  it('keeps the delete dialog open with the reason when the server refuses', async () => {
    renderPage()
    vi.spyOn(api, 'deleteUser').mockRejectedValue(new ApiError(403, "You can't delete a more powerful user"))
    await waitFor(() => expect(screen.getByText('member@x.dev')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: 'Delete member@x.dev' }))
    const dialog = screen.getByRole('dialog', { name: 'Delete user' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      "You can't delete a more powerful user",
    )
    expect(screen.getByRole('dialog', { name: 'Delete user' })).toBeInTheDocument()
  })

  it('surfaces a load failure', async () => {
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: me,
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
    } as never)
    vi.spyOn(api, 'listRoles').mockResolvedValue([])
    vi.spyOn(api, 'listUsers').mockRejectedValue(new Error('403 Admin role required'))
    render(
      <MemoryRouter>
        <ToastProvider>
          <AdminUsers />
        </ToastProvider>
      </MemoryRouter>,
    )
    await waitFor(() => expect(screen.getByText(/Admin role required/)).toBeInTheDocument())
  })
})

describe('AdminUsers empty state', () => {
  it('filters the list by part of an email, and offers to clear a filter that matches nothing', async () => {
    // #290: the list had no filter at all.
    renderPage()
    await screen.findByText('member@x.dev')
    const filter = screen.getByRole('searchbox', { name: 'Filter users by email' })
    fireEvent.change(filter, { target: { value: 'MEMBER' } })
    expect(screen.getAllByRole('row')).toHaveLength(2)
    fireEvent.change(filter, { target: { value: 'nobody' } })
    expect(screen.getByText('No users match “nobody”')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Clear filter' }))
    expect(screen.getAllByRole('row')).toHaveLength(3)
  })

  it('does not claim there are no users when the load failed', async () => {
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: me,
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
    } as never)
    vi.spyOn(api, 'listRoles').mockResolvedValue([])
    vi.spyOn(api, 'listUsers').mockRejectedValue(new Error('gateway timeout'))
    render(
      <MemoryRouter>
        <ToastProvider>
          <AdminUsers />
        </ToastProvider>
      </MemoryRouter>,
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
    fireEvent.click(await screen.findByRole('button', { name: 'Reset password for member@x.dev' }))
  }

  it('resets on Enter in a field, as the other dialogs that take input do', async () => {
    // #282: the dialog was not a form, so Enter did nothing.
    const update = vi.spyOn(api, 'updateUser').mockResolvedValue(other)
    await open()
    const first = screen.getByLabelText('New password *')
    fireEvent.change(first, { target: { value: 'new-password' } })
    fireEvent.change(screen.getByLabelText('Confirm new password *'), { target: { value: 'new-password' } })
    fireEvent.submit(first.closest('form')!)
    await waitFor(() => expect(update).toHaveBeenCalledWith(other.id, { password: 'new-password' }))
  })

  it('asks twice, masked, and only accepts a matching password the API would take', async () => {
    const prompt = vi.spyOn(window, 'prompt')
    const update = vi.spyOn(api, 'updateUser').mockResolvedValue(other)
    await open()
    expect(prompt).not.toHaveBeenCalled()
    const first = screen.getByLabelText('New password *')
    const again = screen.getByLabelText('Confirm new password *')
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
    fireEvent.change(screen.getByLabelText('New password *'), { target: { value: 'new-password' } })
    fireEvent.change(screen.getByLabelText('Confirm new password *'), {
      target: { value: 'new-password' },
    })
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Reset password' }))
    expect(await screen.findByText('password: too short')).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })
})

describe('AdminUsers permissions', () => {
  const viewerWith = (permissions: string[], role = 'custom'): User => ({
    ...me,
    id: 'v1',
    email: 'viewer@x.dev',
    role,
    role_name: 'Custom',
    permissions,
  })
  const ALL = contract.roles.ADMIN
  const without = (...gone: string[]) => ALL.filter((p) => !gone.includes(p))

  it('offers New user only with users:create', async () => {
    renderPage([me, other], viewerWith(without('users:create')))
    await waitFor(() => expect(screen.getByText('member@x.dev')).toBeInTheDocument())
    expect(screen.queryByText('New user')).toBeNull()
  })

  it('offers Reset password only with users:update', async () => {
    renderPage([me, other], viewerWith(without('users:update')))
    await waitFor(() => expect(screen.getByText('member@x.dev')).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: /^Reset password for/ })).toBeNull()
  })

  it('offers Delete only with users:delete', async () => {
    renderPage([me, other], viewerWith(without('users:delete')))
    await waitFor(() => expect(screen.getByText('member@x.dev')).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: 'Delete member@x.dev' })).toBeNull()
  })

  it('shows the role as text, not a control, without users:set_role', async () => {
    renderPage([me, other], viewerWith(without('users:set_role')))
    await waitFor(() => expect(screen.getByText('member@x.dev')).toBeInTheDocument())
    expect(screen.queryByLabelText('Role for member@x.dev')).toBeNull()
    expect(screen.getByText('Member', { selector: '.tag' })).toBeInTheDocument()
  })

  it('offers no role the user could not grant', async () => {
    const small = roleRow('r9', 'Runs only', ['runs:view'], false)
    const viewer = viewerWith(
      ['users:view', 'users:set_role', 'users:create', 'roles:view', 'runs:view'],
      'r1',
    )
    const target: User = { ...other, id: 'u3', email: 'small@x.dev', role: 'r9', role_name: 'Runs only' }
    renderPage([viewer, target], viewer, [adminRole, memberRole, small])
    await waitFor(() => expect(screen.getByLabelText('Role for small@x.dev')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('Role for small@x.dev'))
    await waitFor(() => expect(document.querySelectorAll('[role=option]').length).toBeGreaterThan(0))
    const offered = [...document.querySelectorAll<HTMLElement>('[role=option]')]
    const enabled = offered
      .filter((o) => o.getAttribute('aria-disabled') !== 'true')
      .map((o) => o.textContent)
    expect(enabled).toEqual(['Runs only'])
  })

  it('offers no actions on a user whose role allows more than yours', async () => {
    const viewer = viewerWith(
      ['users:view', 'users:update', 'users:delete', 'users:set_role', 'roles:view', 'runs:view'],
      'r1',
    )
    renderPage([viewer, me], viewer, [adminRole, memberRole])
    await waitFor(() => expect(screen.getByText('admin@x.dev')).toBeInTheDocument())
    const row = within(screen.getByText('admin@x.dev').closest('tr')!)
    expect(row.queryByLabelText('Role for admin@x.dev')).toBeNull()
    expect(row.queryByRole('button', { name: /^Reset password for/ })).toBeNull()
    expect(row.queryByRole('button', { name: 'Delete admin@x.dev' })).toBeNull()
    expect(row.getByText('Admin', { selector: '.tag' })).toBeInTheDocument()
  })

  it('shows each user by the name of their role, custom ones included', async () => {
    const t: User = { ...other, id: 'u4', email: 'op@x.dev', role: 'r5', role_name: 'Operators' }
    renderPage([me, t])
    await waitFor(() => expect(screen.getByText('op@x.dev')).toBeInTheDocument())
    expect(screen.getByLabelText('Role for op@x.dev')).toHaveTextContent('Operators')
  })

  it('does not fetch roles without roles:view, and still lists the users', async () => {
    const viewer = viewerWith(['users:view'])
    renderPage([me, other], viewer)
    await waitFor(() => expect(screen.getByText('member@x.dev')).toBeInTheDocument())
    expect(api.listRoles).not.toHaveBeenCalled()
    expect(screen.getByText('Member', { selector: '.tag' })).toBeInTheDocument()
  })
})

describe('AdminUsers and the API keys a user made', () => {
  // Keys belong to the tenant and outlive their creator, so deleting a departed user or
  // resetting a compromised one leaves their keys working; the dialogs say which.
  const theirKey = {
    id: 'k1',
    name: 'ci-deploy',
    prefix: 'drk_abcdefgh',
    permissions: ['runs:view'],
    created_by: 'member@x.dev',
    created_by_id: 'u2',
    created_at: '2026-10-01T00:00:00Z',
    expires_at: '2027-01-01T00:00:00Z',
    last_used_at: null,
    expired: false,
    connection_ids: [],
    allowed_ips: [],
  }

  it('names them when deleting the user', async () => {
    renderPage()
    vi.spyOn(api, 'listApiKeys').mockResolvedValue([theirKey])
    fireEvent.click(await screen.findByRole('button', { name: 'Delete member@x.dev' }))
    const dialog = screen.getByRole('dialog', { name: 'Delete user' })
    expect(await within(dialog).findByText('ci-deploy')).toBeInTheDocument()
    expect(within(dialog).getByRole('link', { name: 'Review it' })).toHaveAttribute(
      'href',
      '/admin/api-keys?created_by=u2',
    )
  })

  it('names them when resetting the password', async () => {
    renderPage()
    vi.spyOn(api, 'listApiKeys').mockResolvedValue([theirKey])
    fireEvent.click(await screen.findByRole('button', { name: /^Reset password for/ }))
    const dialog = screen.getByRole('dialog', { name: 'Reset password' })
    expect(await within(dialog).findByText('ci-deploy')).toBeInTheDocument()
  })
})
