import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import AdminTeams from './AdminTeams'
import TeamNew from './TeamNew'
import TeamEdit from './TeamEdit'
import { ApiError, api, type Team, type UserRow } from '../api/client'
import { ToastProvider } from '../toast/ToastContext'
import { signInAs } from '../test/signIn'

afterEach(() => vi.restoreAllMocks())

const user = (id: string, email: string): UserRow => ({
  id,
  email,
  tenant_id: 't1',
  role: 'MEMBER',
  role_name: 'Member',
})
const users = [user('u1', 'a@b.com'), user('u2', 'ana@b.com'), user('u3', 'bo@b.com')]
const team = (over: Partial<Team> = {}): Team => ({
  id: 'team-1',
  name: 'Analysts',
  description: 'Reads the warehouse',
  members: [{ id: 'u2', email: 'ana@b.com' }],
  ...over,
})

const stub = (teams: Team[] = [team()]) => {
  vi.spyOn(api, 'listTeams').mockResolvedValue(teams)
  vi.spyOn(api, 'getTeam').mockImplementation((id) => {
    const found = teams.find((t) => t.id === id)
    return found ? Promise.resolve(found) : Promise.reject(new ApiError(404, 'Team not found'))
  })
  vi.spyOn(api, 'listUsers').mockResolvedValue(users)
}
// The list and the team pages together, so a test follows the links between them.
const renderPage = (path = '/admin/teams') =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <ToastProvider>
        <Routes>
          <Route path="/admin/teams" element={<AdminTeams />} />
          <Route path="/admin/teams/new" element={<TeamNew />} />
          <Route path="/admin/teams/:id" element={<TeamEdit />} />
        </Routes>
      </ToastProvider>
    </MemoryRouter>,
  )

describe('Teams', () => {
  it('lists each team with how many are in it', async () => {
    signInAs('ADMIN')
    stub([team(), team({ id: 'team-2', name: 'Finance', description: null, members: [] })])
    renderPage()
    const row = (await screen.findByRole('link', { name: 'Analysts' })).closest('tr')!
    expect(within(row).getByText('Reads the warehouse')).toBeVisible()
    expect(within(row).getByText('1')).toBeVisible()
    expect(screen.getByRole('link', { name: 'Finance' })).toBeVisible()
    expect(screen.getByRole('link', { name: /New team/ })).toHaveAttribute('href', '/admin/teams/new')
  })

  it('says what having no team means', async () => {
    signInAs('ADMIN')
    stub([])
    renderPage()
    expect(await screen.findByText('No teams yet')).toBeVisible()
    expect(screen.getByText(/a restricted connection is for admins only/)).toBeVisible()
  })

  it('offers no new team to someone who can only see them', async () => {
    signInAs(['teams:view'])
    stub()
    renderPage()
    await screen.findByRole('link', { name: 'Analysts' })
    expect(screen.queryByRole('link', { name: /New team/ })).toBeNull()
  })

  it('creates a team with the users ticked', async () => {
    signInAs('ADMIN')
    stub()
    const create = vi.spyOn(api, 'createTeam').mockResolvedValue(team())
    renderPage('/admin/teams/new')
    const save = await screen.findByRole('button', { name: 'Save team' })
    expect(save).toBeDisabled()
    expect(screen.getByText('Give the team a name.')).toBeVisible()
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: ' Data ' } })
    fireEvent.click(screen.getByRole('checkbox', { name: 'bo@b.com' }))
    fireEvent.click(save)
    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({ name: 'Data', description: null, member_ids: ['u3'] }),
    )
    // Back on the list.
    expect(await screen.findByRole('heading', { name: 'Teams' })).toBeVisible()
  })

  it('edits a team, showing who is in it', async () => {
    signInAs('ADMIN')
    stub()
    const update = vi.spyOn(api, 'updateTeam').mockResolvedValue(team())
    renderPage('/admin/teams/team-1')
    expect(await screen.findByRole('checkbox', { name: 'ana@b.com' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'bo@b.com' })).not.toBeChecked()
    fireEvent.click(screen.getByRole('checkbox', { name: 'bo@b.com' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save team' }))
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith('team-1', {
        name: 'Analysts',
        description: 'Reads the warehouse',
        member_ids: ['u2', 'u3'],
      }),
    )
  })

  it('lets someone outside the team take members out but not add any, and says why', async () => {
    // The API's rule: a member uses every connection restricted to the team.
    signInAs(['teams:view', 'teams:update', 'users:view'])
    stub()
    renderPage('/admin/teams/team-1')
    expect(await screen.findByRole('checkbox', { name: 'ana@b.com' })).toBeEnabled()
    expect(screen.getByRole('checkbox', { name: 'bo@b.com' })).toBeDisabled()
    expect(screen.getByRole('checkbox', { name: 'a@b.com' })).toBeDisabled()
    expect(screen.getByText(/Only an Admin or a member of the team can add members to it/)).toBeVisible()
  })

  it('lets a member of the team add others', async () => {
    signInAs(['teams:view', 'teams:update', 'users:view'], { id: 'u2', email: 'ana@b.com' })
    stub()
    renderPage('/admin/teams/team-1')
    expect(await screen.findByRole('checkbox', { name: 'bo@b.com' })).toBeEnabled()
  })

  it('shows a team read-only, from the team alone, to someone who can only see it', async () => {
    signInAs(['teams:view'])
    stub()
    const listUsers = vi.spyOn(api, 'listUsers')
    renderPage('/admin/teams/team-1')
    expect(await screen.findByText('You can see this team but not change it.')).toBeVisible()
    expect(screen.getByRole('checkbox', { name: 'ana@b.com' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Save team' })).toBeNull()
    expect(screen.queryByRole('button', { name: /Delete/ })).toBeNull()
    expect(listUsers).not.toHaveBeenCalled()
  })

  it("shows the server's refusal of a delete in its dialog", async () => {
    signInAs('ADMIN')
    stub()
    vi.spyOn(api, 'deleteTeam').mockRejectedValue(
      new ApiError(409, 'Restricted to this team: connection dw. Take the team off them first.'),
    )
    renderPage('/admin/teams/team-1')
    fireEvent.click(await screen.findByRole('button', { name: 'Delete Analysts' }))
    const dialog = screen.getByRole('dialog', { name: 'Delete team' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete team' }))
    expect(await within(dialog).findByText(/Restricted to this team: connection dw/)).toBeVisible()
  })

  it('says a team is not found', async () => {
    signInAs('ADMIN')
    stub()
    renderPage('/admin/teams/nope')
    expect(await screen.findByText(/Team not found/)).toBeVisible()
  })
})
