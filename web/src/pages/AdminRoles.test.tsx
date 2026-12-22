import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import AdminRoles from './AdminRoles'
import RoleNew from './RoleNew'
import RoleEdit from './RoleEdit'
import { api, type PermissionInfo, type Role } from '../api/client'
import { ToastProvider } from '../toast/ToastContext'
import { signInAs } from '../test/signIn'
import { expectCardLabels } from '../test/cards'

afterEach(() => vi.restoreAllMocks())

const catalog: PermissionInfo[] = [
  { permission: 'pipelines:view', description: 'See pipelines', implies: ['runs:view'] },
  { permission: 'pipelines:update', description: 'Edit pipelines', implies: ['pipelines:view'] },
  { permission: 'pipelines:delete', description: 'Delete pipelines', implies: ['pipelines:view'] },
  { permission: 'runs:view', description: 'See runs', implies: [] },
  { permission: 'roles:view', description: 'See roles', implies: [] },
  { permission: 'roles:create', description: 'Create roles', implies: ['roles:view'] },
  { permission: 'roles:update', description: 'Change roles', implies: ['roles:view'] },
  { permission: 'roles:delete', description: 'Delete roles', implies: ['roles:view'] },
  { permission: 'audit:view', description: 'Read the audit log', implies: [] },
]
const ALL = catalog.map((c) => c.permission)

const role = (over: Partial<Role> = {}): Role => ({
  id: 'r1',
  name: 'Operators',
  description: 'On call',
  builtin: false,
  permissions: ['pipelines:view', 'runs:view'],
  user_count: 0,
  ...over,
})
const admin = role({
  id: 'ADMIN',
  name: 'Admin',
  description: 'Everything',
  builtin: true,
  permissions: ALL,
  user_count: 1,
})
const member = role({
  id: 'MEMBER',
  name: 'Member',
  builtin: true,
  permissions: ['pipelines:view', 'runs:view'],
  user_count: 2,
})

const stub = (roles: Role[] = [admin, member, role()]) => {
  vi.spyOn(api, 'listRoles').mockResolvedValue(roles)
  vi.spyOn(api, 'rolePermissions').mockResolvedValue(catalog)
}
// The list and the role pages together, so a test follows the links between them.
const renderPage = (path = '/admin/roles') =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <ToastProvider>
        <Routes>
          <Route path="/admin/roles" element={<AdminRoles />} />
          <Route path="/admin/roles/new" element={<RoleNew />} />
          <Route path="/admin/roles/:id" element={<RoleEdit />} />
        </Routes>
      </ToastProvider>
    </MemoryRouter>,
  )
const open = async (name: string) => {
  fireEvent.click(await screen.findByRole('link', { name }))
  await screen.findByRole('heading', { level: 1, name: new RegExp(name) })
  await screen.findByText('See pipelines')
}
const newRole = async () => {
  fireEvent.click(await screen.findByRole('link', { name: 'New role' }))
  await screen.findByText('See pipelines')
}
const box = (label: string) => screen.getByLabelText(label) as HTMLInputElement

describe('Roles page', () => {
  it('is titled and lists each role with its users and whether it is built in', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    renderPage()
    expect(screen.getByRole('heading', { level: 1, name: 'Roles' })).toBeInTheDocument()
    const row = (await screen.findByText('Operators')).closest('tr')!
    expect(within(row).getByText('On call')).toBeInTheDocument()
    expect(within(row).queryByText('Built in')).toBeNull()
    const builtin = screen.getByText('Admin').closest('tr')!
    expect(within(builtin).getByText('Built in')).toBeInTheDocument()
  })

  it('names each cell after its column, for the stacked cards a phone shows', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    renderPage()
    await screen.findByText('Operators')
    expectCardLabels(document.querySelector('table.grid')!)
  })

  it('shows loading, then an error and not an empty list when the load fails', async () => {
    signInAs(ALL)
    vi.spyOn(api, 'rolePermissions').mockResolvedValue(catalog)
    vi.spyOn(api, 'listRoles').mockRejectedValue(new Error('boom'))
    renderPage()
    expect(screen.getByText('Loading…')).toBeInTheDocument()
    expect(await screen.findByText(/Could not load roles/)).toBeInTheDocument()
  })

  it('shows a built-in role read-only, with no way to save or delete it', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    renderPage()
    await open('Member')
    expect(box('See pipelines').checked).toBe(true)
    expect(box('See pipelines').disabled).toBe(true)
    expect(box('Edit pipelines').checked).toBe(false)
    expect(screen.getByText(/Built-in roles can't be changed/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save role' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Delete Member' })).toBeNull()
  })

  it('shows each permission by its description and checkbox, never its internal key', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    renderPage()
    await open('Operators')
    expect(screen.getByText('See pipelines')).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/[a-z]+:(view|create|update|delete|operate)/)
  })

  it('ticks what a permission needs, and unticks what needs it', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    renderPage()
    await newRole()

    fireEvent.click(box('Edit pipelines'))
    expect(box('Edit pipelines').checked).toBe(true)
    expect(box('See pipelines').checked).toBe(true)
    expect(box('See runs').checked).toBe(true)

    fireEvent.click(box('See pipelines'))
    expect(box('Edit pipelines').checked).toBe(false)
    expect(box('See pipelines').checked).toBe(false)
    expect(box('See runs').checked).toBe(true)
  })

  it('says which other boxes a tick moved, and nothing when it moved none', async () => {
    // #314: unticking See pipelines emptied the group without a word.
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    renderPage()
    await newRole()

    // Review of #360: the line is on the page, empty, before it has anything to say; a status
    // that arrives with its text already in it may not be announced.
    const said = document.querySelector('.perm-moved')!
    expect(said).toHaveAttribute('role', 'status')
    expect(said).toBeEmptyDOMElement()

    fireEvent.click(box('Edit pipelines'))
    expect(said).toHaveTextContent('Also ticked: See pipelines, See runs, which “Edit pipelines” needs.')
    fireEvent.click(box('Delete pipelines'))
    expect(said).toBeEmptyDOMElement()
    expect(document.querySelector('.perm-moved')).toBe(said)
    fireEvent.click(box('See pipelines'))
    expect(
      screen.getByText('Also unticked: Edit pipelines, Delete pipelines, which need “See pipelines”.'),
    ).toBeInTheDocument()
  })

  it('creates a role with the name, description and ticked permissions', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    const create = vi.spyOn(api, 'createRole').mockResolvedValue(role({ id: 'r2', name: 'Editors' }))
    renderPage()
    await newRole()
    fireEvent.change(screen.getByRole('textbox', { name: 'Name' }), { target: { value: '  Editors ' } })
    fireEvent.click(box('Edit pipelines'))

    fireEvent.click(screen.getByRole('button', { name: 'Save role' }))

    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({
        name: 'Editors',
        description: null,
        permissions: ['pipelines:update', 'pipelines:view', 'runs:view'],
      }),
    )
    // Saved, it goes back to the list.
    expect(await screen.findByRole('heading', { level: 1, name: 'Roles' })).toBeInTheDocument()
  })

  it('opens a role from anywhere on its row', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    renderPage()
    const row = (await screen.findByRole('link', { name: 'Operators' })).closest('tr')!
    fireEvent.click(within(row).getByText('On call'))
    expect(await screen.findByRole('textbox', { name: 'Name' })).toHaveValue('Operators')
  })

  it('says so when the role in the address does not exist', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    renderPage('/admin/roles/gone')
    expect(await screen.findByText(/Role not found/)).toBeInTheDocument()
  })

  it('heads a role that does not exist with its section, linked back', async () => {
    // #140: the error was a bare paragraph with no h1.
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    renderPage('/admin/roles/gone')
    await screen.findByText(/Role not found/)
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Roles')
    expect(screen.getByRole('link', { name: 'Roles' })).toHaveAttribute('href', '/admin/roles')
  })

  it('shows no permission grid, empty or not, until the permission list loads', async () => {
    // #140: New role rendered the form at once, with a grid of no boxes.
    signInAs(ALL, { role: 'ADMIN' })
    vi.spyOn(api, 'listRoles').mockResolvedValue([admin, member, role()])
    vi.spyOn(api, 'rolePermissions').mockImplementation(() => new Promise(() => {}))
    renderPage('/admin/roles/new')
    expect(screen.getByText('Loading the permissions…')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save role' })).toBeNull()
  })

  it('will not save a role without a name', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    renderPage()
    await newRole()
    expect(screen.getByRole('button', { name: 'Save role' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Save role' })).toHaveAccessibleDescription(
      'Give the role a name.',
    )
    expect(screen.getByRole('textbox', { name: 'Name' })).toBeRequired()
  })

  it('shows the server refusal and keeps the form', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    vi.spyOn(api, 'createRole').mockRejectedValue(new Error('A role named Editors already exists'))
    renderPage()
    await newRole()
    fireEvent.change(screen.getByRole('textbox', { name: 'Name' }), { target: { value: 'Editors' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save role' }))
    expect(await screen.findByText('A role named Editors already exists')).toBeInTheDocument()
    expect((screen.getByRole('textbox', { name: 'Name' }) as HTMLInputElement).value).toBe('Editors')
  })

  it('edits a custom role and sends only what it now holds', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    const update = vi.spyOn(api, 'updateRole').mockResolvedValue(role())
    renderPage()
    await open('Operators')
    expect((screen.getByRole('textbox', { name: 'Name' }) as HTMLInputElement).value).toBe('Operators')
    fireEvent.click(box('Delete pipelines'))
    fireEvent.click(screen.getByRole('button', { name: 'Save role' }))
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith('r1', {
        name: 'Operators',
        description: 'On call',
        permissions: ['pipelines:delete', 'pipelines:view', 'runs:view'],
      }),
    )
  })

  it('offers only the permissions the signed-in user holds', async () => {
    signInAs(['roles:view', 'roles:create', 'pipelines:view', 'runs:view'], { role: 'custom' })
    stub()
    renderPage()
    await newRole()
    expect(box('See pipelines').disabled).toBe(false)
    expect(box('Delete pipelines').disabled).toBe(true)
    expect(box('Read the audit log').disabled).toBe(true)
    // Said once, for every way of reaching it, not in a title on each box.
    expect(
      screen.getByText("Grayed-out permissions are ones you don't hold, so you can't grant them."),
    ).toBeVisible()
    expect(box('Delete pipelines')).toHaveAccessibleDescription(
      "Grayed-out permissions are ones you don't hold, so you can't grant them.",
    )
    expect(box('See pipelines')).not.toHaveAccessibleDescription()
    expect(box('Delete pipelines')).not.toHaveAttribute('title')
  })

  it('says nothing about ungrantable permissions to someone who holds them all', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    renderPage()
    await newRole()
    expect(screen.queryByText(/Grayed-out permissions/)).toBeNull()
  })

  it('does not let you edit the role you hold', async () => {
    signInAs(ALL, { role: 'r1' })
    stub()
    renderPage()
    await open('Operators')
    expect(screen.getByText(/You hold this role/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save role' })).toBeNull()
  })

  it('hides New role from someone who cannot create roles, and makes the form read-only without update', async () => {
    signInAs(['roles:view', 'pipelines:view', 'runs:view'], { role: 'custom' })
    stub()
    renderPage()
    await screen.findByText('Operators')
    expect(screen.queryByRole('link', { name: 'New role' })).toBeNull()
    await open('Operators')
    expect(box('See pipelines').disabled).toBe(true)
    expect(screen.queryByRole('button', { name: 'Save role' })).toBeNull()
    expect(screen.getByText('You can see this role but not change it.')).toBeInTheDocument()
  })

  it('deletes an unused role after confirming', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    const del = vi.spyOn(api, 'deleteRole').mockResolvedValue(undefined)
    renderPage()
    await open('Operators')
    fireEvent.click(screen.getByRole('button', { name: 'Delete Operators' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Delete role' }))
    await waitFor(() => expect(del).toHaveBeenCalledWith('r1'))
    expect(await screen.findByRole('heading', { level: 1, name: 'Roles' })).toBeInTheDocument()
  })

  it('keeps a failed save out of the delete dialog, and a refused delete out of the form', async () => {
    // #314: one error slot served both, so the confirmation opened already showing the save's
    // refusal, and a refused delete stayed on the form as if the save had failed.
    signInAs(ALL, { role: 'ADMIN' })
    stub()
    vi.spyOn(api, 'updateRole').mockRejectedValue(new Error('A role named Admin already exists'))
    vi.spyOn(api, 'deleteRole').mockRejectedValue(new Error('Restricted to this role: connection dw'))
    renderPage()
    await open('Operators')
    fireEvent.click(screen.getByRole('button', { name: 'Save role' }))
    await screen.findByText('A role named Admin already exists')

    fireEvent.click(screen.getByRole('button', { name: 'Delete Operators' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).queryByRole('alert')).toBeNull()
    fireEvent.click(within(dialog).getByRole('button', { name: /delete/i }))
    expect(await within(dialog).findByText('Restricted to this role: connection dw')).toBeInTheDocument()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByText('Restricted to this role: connection dw')).toBeNull()
    // Asked again, the dialog starts clean.
    fireEvent.click(screen.getByRole('button', { name: 'Delete Operators' }))
    expect(within(screen.getByRole('dialog')).queryByRole('alert')).toBeNull()
  })

  it('shows a refused delete once, in the dialog', async () => {
    // Review of #357: the form showed it too, as a second alert behind the dialog, and scrolled
    // the page under it.
    signInAs(ALL, { role: 'ADMIN' })
    stub([admin, member, role()])
    vi.spyOn(api, 'deleteRole').mockRejectedValue(new Error('Restricted to this role: connection dw'))
    renderPage()
    await open('Operators')
    fireEvent.click(screen.getByRole('button', { name: 'Delete Operators' }))
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /delete/i }))

    const alerts = await screen.findAllByRole('alert')
    expect(alerts).toHaveLength(1)
    expect(alerts[0].textContent).toBe('Restricted to this role: connection dw')
    expect(screen.getByRole('dialog').contains(alerts[0])).toBe(true)
  })

  it('explains why a role in use cannot be deleted', async () => {
    signInAs(ALL, { role: 'ADMIN' })
    stub([admin, member, role({ user_count: 3 })])
    renderPage()
    await open('Operators')
    const button = screen.getByRole('button', { name: 'Delete Operators' })
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).toHaveAccessibleDescription('3 users have this role')
    expect(screen.getByText('3 users have this role. Give them another role first.')).toBeInTheDocument()
  })

  it('hides Delete from someone without roles:delete', async () => {
    signInAs(
      ALL.filter((p) => p !== 'roles:delete'),
      { role: 'custom' },
    )
    stub()
    renderPage()
    await open('Operators')
    expect(screen.queryByRole('button', { name: 'Delete Operators' })).toBeNull()
  })
})
