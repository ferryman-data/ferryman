import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import ApiKeys from './ApiKeys'
import ApiKeyNew from './ApiKeyNew'
import { api, ApiError, type ApiKey, type Connection, type PermissionInfo } from '../api/client'
import { expectCardLabels } from '../test/cards'
import { signInAs } from '../test/signIn'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())

const DAY = 86_400_000
const inDays = (n: number) => new Date(Date.now() + n * DAY - 3_600_000).toISOString()

const key = (over: Partial<ApiKey> = {}): ApiKey => ({
  id: 'k1',
  name: 'ci-deploy',
  prefix: 'drk_ab12cd34',
  permissions: ['pipelines:operate', 'pipelines:view', 'runs:view'],
  created_by: 'admin@x.dev',
  created_by_id: 'u1',
  created_at: '2026-10-24T10:00:00Z',
  expires_at: inDays(90),
  last_used_at: null,
  expired: false,
  connection_ids: [],
  allowed_ips: [],
  ...over,
})

const CATALOG: PermissionInfo[] = [
  {
    permission: 'pipelines:view',
    description: 'See pipelines and their configuration',
    implies: ['runs:view'],
  },
  {
    permission: 'pipelines:operate',
    description: 'Run, pause, resume, disable and enable pipelines, and cancel runs',
    implies: ['pipelines:view'],
  },
  { permission: 'pipelines:delete', description: 'Delete pipelines', implies: ['pipelines:view'] },
  { permission: 'runs:view', description: 'See run history', implies: [] },
]

function stub(keys: ApiKey[] = [key()]) {
  vi.spyOn(api, 'listApiKeys').mockResolvedValue(keys)
  vi.spyOn(api, 'apiKeyPermissions').mockResolvedValue(CATALOG)
}

// The list and the new-key page together, so a test follows the link between them.
const renderPage = (url = '/admin/api-keys') =>
  render(
    <MemoryRouter initialEntries={[url]}>
      <ToastProvider>
        <Routes>
          <Route path="/admin/api-keys" element={<ApiKeys />} />
          <Route path="/admin/api-keys/new" element={<ApiKeyNew />} />
        </Routes>
      </ToastProvider>
    </MemoryRouter>,
  )
const newKey = async () => {
  fireEvent.click(await screen.findByRole('link', { name: 'New API key' }))
  await screen.findByRole('heading', { level: 1, name: /New API key/ })
}

const rowOf = async (name: string) =>
  (await screen.findByText(name, { selector: 'td.grow button' })).closest('tr')!

describe('API keys', () => {
  it('lists each key by name and prefix, never the key itself', async () => {
    signInAs('ADMIN')
    stub()
    renderPage()
    expect(screen.getByRole('heading', { level: 1, name: 'API keys' })).toBeInTheDocument()
    const row = await rowOf('ci-deploy')
    expect(within(row).getByText('drk_ab12cd34…')).toBeInTheDocument()
    expect(within(row).getByText('3')).toBeInTheDocument()
    expect(within(row).getByText('Never')).toBeInTheDocument()
    expect(within(row).getByText('Expires in 90 days')).toBeInTheDocument()
    expectCardLabels(row.closest('table')!)
  })

  it('warns about a key close to expiry and marks an expired one', async () => {
    signInAs('ADMIN')
    stub([
      key({ id: 'a', name: 'soon', expires_at: inDays(5) }),
      key({ id: 'b', name: 'old', expired: true }),
    ])
    renderPage()
    expect(within(await rowOf('soon')).getByText('Expires in 5 days')).toHaveClass('pill', 'warn')
    expect(within(await rowOf('old')).getByText('Expired')).toHaveClass('pill', 'fail')
  })

  it('shows loading, then an empty state that says what a key is for', async () => {
    signInAs('ADMIN')
    let resolve!: (k: ApiKey[]) => void
    vi.spyOn(api, 'listApiKeys').mockReturnValue(new Promise((r) => (resolve = r)))
    vi.spyOn(api, 'apiKeyPermissions').mockResolvedValue(CATALOG)
    renderPage()
    expect(screen.getByText('Loading…')).toBeInTheDocument()
    resolve([])
    expect(await screen.findByText('No API keys')).toBeInTheDocument()
  })

  it('shows no key form, empty or not, until the permissions a key may hold have loaded', async () => {
    // #140: the form rendered at once with no boxes, and stayed under a load error.
    signInAs('ADMIN')
    vi.spyOn(api, 'listApiKeys').mockResolvedValue([])
    const permissions = vi.spyOn(api, 'apiKeyPermissions').mockImplementation(() => new Promise(() => {}))
    const { unmount } = renderPage('/admin/api-keys/new')
    expect(screen.getByText('Loading the permissions…')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Create key' })).toBeNull()
    unmount()
    permissions.mockRejectedValue(new ApiError(500, 'boom'))
    renderPage('/admin/api-keys/new')
    expect(await screen.findByText(/the permissions a key may hold/)).toHaveClass('error')
    expect(screen.queryByText('Loading…')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Create key' })).toBeNull()
  })

  it('creates a key, ticking what a permission needs, and shows the key once', async () => {
    signInAs('ADMIN')
    stub([])
    const create = vi.spyOn(api, 'createApiKey').mockResolvedValue({
      ...key({ name: 'ci' }),
      token: 'drk_the-whole-secret-key',
    })
    renderPage()
    await newKey()
    const create_ = screen.getByRole('button', { name: 'Create key' })
    expect(create_).toBeDisabled()
    expect(screen.getByText('Name the key.')).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Name *'), { target: { value: ' ci ' } })
    fireEvent.click(await screen.findByLabelText(CATALOG[1].description))
    expect(screen.getByLabelText('See pipelines and their configuration')).toBeChecked()
    expect(screen.getByLabelText('See run history')).toBeChecked()
    fireEvent.click(screen.getByLabelText('180 days'))
    fireEvent.click(create_)

    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({
        name: 'ci',
        permissions: ['pipelines:operate', 'pipelines:view', 'runs:view'],
        expires_in_days: 180,
        connection_ids: [],
        allowed_ips: [],
      }),
    )
    const dialog = await screen.findByRole('dialog', { name: 'Copy your new API key' })
    expect(within(dialog).getByLabelText('New API key')).toHaveValue('drk_the-whole-secret-key')
    expect(within(dialog).queryByRole('button', { name: 'Cancel' })).toBeNull()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Done' }))
    // Done goes back to the list, and the key is gone with the page.
    expect(await screen.findByRole('heading', { level: 1, name: 'API keys' })).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByDisplayValue('drk_the-whole-secret-key')).toBeNull()
  })

  it('says which other boxes a tick or an untick moved, as the role form does', async () => {
    signInAs('ADMIN')
    stub([])
    renderPage('/admin/api-keys/new')
    fireEvent.click(await screen.findByLabelText(CATALOG[1].description))
    expect(screen.getByRole('status')).toHaveTextContent(
      'Also ticked: See pipelines and their configuration, See run history, which “Run, pause, resume, disable and enable pipelines, and cancel runs” needs.',
    )
    fireEvent.click(screen.getByLabelText('See run history'))
    expect(screen.getByRole('status')).toHaveTextContent(/^Also unticked: .+ which need “See run history”\.$/)
  })

  it('goes back to the list on Cancel, creating nothing', async () => {
    signInAs('ADMIN')
    stub([])
    const create = vi.spyOn(api, 'createApiKey')
    renderPage()
    await newKey()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(await screen.findByRole('heading', { level: 1, name: 'API keys' })).toBeInTheDocument()
    expect(create).not.toHaveBeenCalled()
  })

  it('takes a custom expiry of 1 to 365 days', async () => {
    signInAs('ADMIN')
    stub([])
    renderPage()
    await newKey()
    fireEvent.change(screen.getByLabelText('Name *'), { target: { value: 'ci' } })
    fireEvent.click(await screen.findByLabelText('See run history'))
    fireEvent.click(screen.getByLabelText('Custom'))
    fireEvent.change(screen.getByLabelText('Days'), { target: { value: '400' } })
    expect(screen.getByText('Expiry must be 1 to 365 days.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create key' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Days'), { target: { value: '7' } })
    expect(screen.getByRole('button', { name: 'Create key' })).toBeEnabled()
  })

  it('offers only what the user holds to grant', async () => {
    signInAs(['api_keys:view', 'api_keys:create', 'pipelines:view', 'runs:view'])
    stub([])
    renderPage()
    await newKey()
    expect(await screen.findByLabelText('Delete pipelines')).toBeDisabled()
    expect(screen.getByLabelText('See run history')).toBeEnabled()
    expect(
      screen.getByText("Grayed-out permissions are ones you don't hold, so you can't grant them."),
    ).toBeVisible()
    expect(screen.getByLabelText('Delete pipelines')).toHaveAccessibleDescription(
      "Grayed-out permissions are ones you don't hold, so you can't grant them.",
    )
    expect(screen.getByLabelText('See run history')).not.toHaveAccessibleDescription()
  })

  it('reports a refused create in the form', async () => {
    signInAs('ADMIN')
    stub([])
    vi.spyOn(api, 'createApiKey').mockRejectedValue(new Error('An API key named ci already exists'))
    renderPage()
    await newKey()
    fireEvent.change(screen.getByLabelText('Name *'), { target: { value: 'ci' } })
    fireEvent.click(await screen.findByLabelText('See run history'))
    fireEvent.click(screen.getByRole('button', { name: 'Create key' }))
    expect(await screen.findByText('An API key named ci already exists')).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('revokes a key after naming it in the confirmation', async () => {
    signInAs('ADMIN')
    stub()
    const revoke = vi.spyOn(api, 'revokeApiKey').mockResolvedValue(undefined)
    renderPage()
    fireEvent.click(within(await rowOf('ci-deploy')).getByRole('button', { name: 'Revoke ci-deploy' }))
    const dialog = screen.getByRole('dialog', { name: 'Revoke API key' })
    expect(within(dialog).getByText('ci-deploy')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Revoke' }))
    await waitFor(() => expect(revoke).toHaveBeenCalledWith('k1'))
  })

  it('keeps the revoke dialog open with the reason when the server refuses', async () => {
    signInAs('ADMIN')
    stub()
    vi.spyOn(api, 'revokeApiKey').mockRejectedValue(new ApiError(403, 'Missing permission: api_keys:revoke'))
    renderPage()
    fireEvent.click(within(await rowOf('ci-deploy')).getByRole('button', { name: 'Revoke ci-deploy' }))
    const dialog = screen.getByRole('dialog', { name: 'Revoke API key' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Revoke' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Missing permission: api_keys:revoke')
  })

  it('hides create and revoke from someone who may only look', async () => {
    signInAs(['api_keys:view'])
    stub()
    const permissions = vi.spyOn(api, 'apiKeyPermissions')
    renderPage()
    await rowOf('ci-deploy')
    expect(screen.queryByRole('link', { name: 'New API key' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Revoke ci-deploy' })).toBeNull()
    expect(permissions).not.toHaveBeenCalled()
  })

  it('rotates a key: same name, a new secret shown once, a new expiry', async () => {
    signInAs('ADMIN')
    stub()
    const rotate = vi.spyOn(api, 'rotateApiKey').mockResolvedValue({ ...key(), token: 'drk_rotated-secret' })
    renderPage()
    fireEvent.click(within(await rowOf('ci-deploy')).getByRole('button', { name: 'Rotate ci-deploy' }))
    const dialog = screen.getByRole('dialog', { name: 'Rotate API key' })
    expect(within(dialog).getByText(/current secret stops working at once/)).toBeInTheDocument()
    fireEvent.click(within(dialog).getByLabelText('365 days'))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Rotate key' }))
    await waitFor(() => expect(rotate).toHaveBeenCalledWith('k1', { expires_in_days: 365 }))
    const shown = await screen.findByRole('dialog', { name: 'Copy your new API key' })
    expect(within(shown).getByLabelText('New API key')).toHaveValue('drk_rotated-secret')
  })

  it('says when rotating took a restricted connection off the key', async () => {
    signInAs('ADMIN')
    stub([key({ connection_ids: ['c1', 'c2'] })])
    vi.spyOn(api, 'rotateApiKey').mockResolvedValue({
      ...key({ connection_ids: ['c1'] }),
      token: 'drk_rotated-secret',
    })
    renderPage()
    fireEvent.click(within(await rowOf('ci-deploy')).getByRole('button', { name: 'Rotate ci-deploy' }))
    expect(screen.getByRole('dialog', { name: 'Rotate API key' })).toHaveTextContent(
      "A restricted connection you can't use is taken off its list.",
    )
    fireEvent.click(screen.getByRole('button', { name: 'Rotate key' }))
    const shown = await screen.findByRole('dialog', { name: 'Copy your new API key' })
    expect(shown).toHaveTextContent('It no longer uses one restricted connection it was given')
  })

  it('keeps the rotate dialog open with the reason when the server refuses', async () => {
    signInAs('ADMIN')
    stub()
    vi.spyOn(api, 'rotateApiKey').mockRejectedValue(
      new Error("You can't grant what you don't hold: pipelines:delete"),
    )
    renderPage()
    fireEvent.click(within(await rowOf('ci-deploy')).getByRole('button', { name: 'Rotate ci-deploy' }))
    fireEvent.click(screen.getByRole('button', { name: 'Rotate key' }))
    expect(await screen.findByText(/pipelines:delete/)).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'Rotate API key' })).toBeInTheDocument()
  })

  it('shows only the keys one person made when the URL names them', async () => {
    signInAs('ADMIN')
    stub([
      key({ id: 'a', name: 'mine', created_by: 'admin@x.dev', created_by_id: 'u1' }),
      key({ id: 'b', name: 'theirs', created_by: 'leaver@x.dev', created_by_id: 'u2' }),
    ])
    renderPage('/admin/api-keys?created_by=u2')
    await rowOf('theirs')
    expect(screen.queryByText('mine', { selector: 'td.grow button' })).toBeNull()
    fireEvent.click(screen.getByLabelText('Filter by creator'))
    fireEvent.click(await screen.findByRole('option', { name: 'Anyone' }))
    expect(await screen.findByText('mine', { selector: 'td.grow button' })).toBeInTheDocument()
  })

  it('does not say the person named has no keys before the list arrives', async () => {
    signInAs('ADMIN')
    vi.spyOn(api, 'listApiKeys').mockReturnValue(new Promise(() => {}))
    renderPage('/admin/api-keys?created_by=u2')
    expect(screen.getByText('Loading…')).toBeInTheDocument()
    expect(screen.queryByText(/No working or expired keys/)).toBeNull()
  })

  it('says when the person named has no keys, and offers all of them', async () => {
    signInAs('ADMIN')
    stub()
    renderPage('/admin/api-keys?created_by=nobody')
    expect(await screen.findByText(/No working or expired keys were made by this person/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Show all' }))
    expect(await rowOf('ci-deploy')).toBeInTheDocument()
  })

  it('offers rotation only to someone who may create keys', async () => {
    signInAs(['api_keys:view', 'api_keys:revoke'])
    stub()
    renderPage()
    const row = await rowOf('ci-deploy')
    expect(within(row).queryByRole('button', { name: 'Rotate ci-deploy' })).toBeNull()
    expect(within(row).getByRole('button', { name: 'Revoke ci-deploy' })).toBeInTheDocument()
  })
})

describe('API keys and restricted connections', () => {
  it('lets a key list the restricted connections its maker may use', async () => {
    signInAs('ADMIN')
    stub([])
    const conn = (over: Partial<Connection>): Connection => ({
      id: 'x',
      name: 'x',
      roles: ['source'],
      connector: 'postgres',
      database_key: 'x',
      config: {},
      access_teams: null,
      cloud_credential: null,
      usable: true,
      ...over,
    })
    vi.spyOn(api, 'listConnections').mockResolvedValue([
      conn({ id: 'open', name: 'open-db' }),
      conn({ id: 'fin', name: 'finance', access_teams: [] }),
      conn({ id: 'hr', name: 'hr', access_teams: [], usable: false }),
    ])
    const create = vi.spyOn(api, 'createApiKey').mockResolvedValue({ ...key({ name: 'ci' }), token: 'drk_x' })
    renderPage()
    await newKey()
    fireEvent.change(screen.getByLabelText('Name *'), { target: { value: 'ci' } })
    fireEvent.click(await screen.findByLabelText('See run history'))
    // Only restricted connections the maker may use are offered.
    fireEvent.click(await screen.findByRole('checkbox', { name: 'finance' }))
    expect(screen.queryByRole('checkbox', { name: 'hr' })).toBeNull()
    expect(screen.queryByRole('checkbox', { name: 'open-db' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Create key' }))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].connection_ids).toEqual(['fin'])
  })
})

describe('API keys and allowed addresses', () => {
  it('sends the addresses typed on the new-key page, one per line', async () => {
    signInAs('ADMIN')
    stub([])
    const create = vi.spyOn(api, 'createApiKey').mockResolvedValue({ ...key({ name: 'ci' }), token: 'drk_x' })
    renderPage()
    await newKey()
    fireEvent.change(screen.getByLabelText('Name *'), { target: { value: 'ci' } })
    fireEvent.click(await screen.findByLabelText('See run history'))
    fireEvent.change(screen.getByLabelText('Allowed addresses'), {
      target: { value: '203.0.113.0/24\n 10.0.0.1 \n' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Create key' }))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0].allowed_ips).toEqual(['203.0.113.0/24', '10.0.0.1'])
  })

  it('lists where each key may be used from', async () => {
    signInAs('ADMIN')
    stub([
      key({ id: 'a', name: 'anywhere' }),
      key({ id: 'b', name: 'office', allowed_ips: ['203.0.113.0/24'] }),
      key({ id: 'c', name: 'ci', allowed_ips: ['203.0.113.0/24', '10.0.0.1'] }),
    ])
    renderPage()
    expect(within(await rowOf('anywhere')).getByText('Any')).toBeInTheDocument()
    expect(within(await rowOf('office')).getByText('203.0.113.0/24')).toBeInTheDocument()
    expect(within(await rowOf('ci')).getByText('2 ranges')).toBeInTheDocument()

    // The whole list is in the key's details, open to anyone who can see the key.
    fireEvent.click(screen.getByRole('button', { name: 'ci' }))
    const details = await screen.findByRole('dialog', { name: 'ci' })
    expect(within(details).getByText('203.0.113.0/24')).toBeInTheDocument()
    expect(within(details).getByText('10.0.0.1')).toBeInTheDocument()
  })

  it('opens a key s details from anywhere on its row, but not from its actions', async () => {
    // #141: only the name opened them, where every other list opens from the whole row.
    signInAs('ADMIN')
    stub()
    renderPage()
    const row = await rowOf('ci-deploy')
    fireEvent.click(within(row).getByText('Never'))
    expect(await screen.findByRole('dialog', { name: 'ci-deploy' })).toBeInTheDocument()
    fireEvent.click(
      within(screen.getByRole('dialog', { name: 'ci-deploy' })).getByRole('button', { name: 'Close' }),
    )
    fireEvent.click(within(row).getByRole('button', { name: 'Rotate ci-deploy' }))
    expect(screen.queryByRole('dialog', { name: 'ci-deploy' })).toBeNull()
    expect(screen.getByRole('dialog', { name: 'Rotate API key' })).toBeInTheDocument()
  })

  it('shows a key s details, permissions in words, to someone who may only look', async () => {
    signInAs(['api_keys:view'])
    stub([key({ last_used_at: null })])
    renderPage()
    const row = await rowOf('ci-deploy')
    expect(row.querySelectorAll('[title]')).toHaveLength(0)

    fireEvent.click(within(row).getByRole('button', { name: 'ci-deploy' }))
    const details = await screen.findByRole('dialog', { name: 'ci-deploy' })
    expect(await within(details).findByText('Pipelines')).toBeInTheDocument()
    expect(
      within(details).getByText(
        'See pipelines and their configuration, Run, pause, resume, disable and enable pipelines, and cancel runs',
      ),
    ).toBeInTheDocument()
    expect(within(details).getByText('See run history')).toBeInTheDocument()
    expect(within(details).getByText('drk_ab12cd34…')).toBeInTheDocument()
    expect(within(details).getByText('Never')).toBeInTheDocument()
    expect(within(details).getByText(/^admin@x\.dev, /)).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/pipelines:operate/)

    // Read-only: one Close, no Cancel or confirm.
    expect(
      within(details)
        .getAllByRole('button')
        .map((b) => b.textContent),
    ).toEqual(['Close'])
    fireEvent.click(within(details).getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('changes a key s addresses in a dialog, keeping what was typed when refused', async () => {
    signInAs('ADMIN')
    stub([key({ allowed_ips: ['203.0.113.0/24'] })])
    const update = vi
      .spyOn(api, 'updateApiKey')
      .mockRejectedValueOnce(new ApiError(400, 'Not an address or range: nope'))
      .mockResolvedValueOnce(key({ allowed_ips: ['10.0.0.0/8'] }))
    renderPage()
    fireEvent.click(
      within(await rowOf('ci-deploy')).getByRole('button', { name: 'Edit addresses for ci-deploy' }),
    )
    const dialog = screen.getByRole('dialog', { name: 'Allowed addresses' })
    const field = within(dialog).getByLabelText('Addresses and ranges')
    expect(field).toHaveValue('203.0.113.0/24')
    fireEvent.change(field, { target: { value: 'nope' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save addresses' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Not an address or range: nope')
    expect(field).toHaveValue('nope')
    fireEvent.change(field, { target: { value: '10.0.0.0/8' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save addresses' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(update).toHaveBeenLastCalledWith('k1', { allowed_ips: ['10.0.0.0/8'] })
  })

  it('offers the addresses only to someone who may create keys', async () => {
    signInAs(['api_keys:view'])
    stub()
    renderPage()
    await rowOf('ci-deploy')
    expect(screen.queryByRole('button', { name: 'Edit addresses for ci-deploy' })).toBeNull()
  })
})
