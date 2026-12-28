import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import Organization from './Organization'
import { api, ApiError, type CloudCredential, type SecretStore } from '../api/client'
import * as auth from '../auth/AuthContext'
import { signInAs } from '../test/signIn'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())

const credential = (over: Partial<CloudCredential> = {}): CloudCredential => ({
  id: 'c1',
  name: 'prod-azure',
  provider: 'azure',
  settings: { directory_id: 'contoso.onmicrosoft.com', client_id: 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee' },
  access_teams: [],
  created_at: '2026-10-26T10:00:00Z',
  updated_at: '2026-10-26T10:00:00Z',
  ...over,
})

const stubCredentials = (list: CloudCredential[] = []) => {
  vi.spyOn(api, 'listCloudCredentials').mockResolvedValue(list)
  vi.spyOn(api, 'cloudCredentialAccessTeams').mockResolvedValue([
    { key: 'team-1', name: 'Analysts' },
    { key: 'r1', name: 'Operators' },
  ])
}

const store = (over: Partial<SecretStore> = {}): SecretStore => ({
  id: 's1',
  name: 'Prod vault',
  type: 'azure_key_vault',
  settings: { vault: 'prod-vault' },
  sign_in: 'host',
  cloud_credential: null,
  allowed_names: ['db-*', 'warehouse-password'],
  access_teams: ['team-1'],
  connections: [],
  created_at: '2026-12-11T10:00:00Z',
  updated_at: '2026-12-11T10:00:00Z',
  ...over,
})

const stubStores = (list: SecretStore[] = []) => {
  vi.spyOn(api, 'listSecretStores').mockResolvedValue(list)
  vi.spyOn(api, 'secretStoreAccessTeams').mockResolvedValue([{ key: 'team-1', name: 'Analysts' }])
}

beforeEach(() => {
  stubCredentials()
  stubStores()
})

const renderPage = () =>
  render(
    <MemoryRouter>
      <ToastProvider>
        <Organization />
      </ToastProvider>
    </MemoryRouter>,
  )

describe('Organization page', () => {
  it('shows the current name and saves a new one, then reads it back', async () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    const reload = vi.fn().mockResolvedValue(undefined)
    vi.spyOn(auth, 'useAuth').mockReturnValue({ ...auth.useAuth(), reload })
    const rename = vi.spyOn(api, 'renameOrganization').mockResolvedValue({ id: 't1', name: 'Acme Data' })
    renderPage()
    expect(screen.getByRole('heading', { level: 1, name: 'Organization' })).toBeInTheDocument()
    const field = screen.getByRole('textbox', { name: 'Name' })
    expect(field).toHaveValue('default')
    const save = screen.getByRole('button', { name: 'Save name' })
    expect(save).toBeDisabled()
    fireEvent.change(field, { target: { value: '  Acme Data ' } })
    expect(save).toHaveAttribute('type', 'submit')
    fireEvent.submit(field.closest('form')!)
    await waitFor(() => expect(rename).toHaveBeenCalledWith('Acme Data'))
    await waitFor(() => expect(reload).toHaveBeenCalled())
    expect(await screen.findByText('Organization renamed to Acme Data')).toBeInTheDocument()
  })

  it('does not call a saved name refused when it could not be read back', async () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    const reload = vi.fn().mockRejectedValue(new Error('Failed to fetch'))
    vi.spyOn(auth, 'useAuth').mockReturnValue({ ...auth.useAuth(), reload })
    vi.spyOn(api, 'renameOrganization').mockResolvedValue({ id: 't1', name: 'Acme Data' })
    renderPage()
    const field = screen.getByRole('textbox', { name: 'Name' })
    fireEvent.change(field, { target: { value: 'Acme Data' } })
    fireEvent.submit(field.closest('form')!)
    expect(await screen.findByText('Organization renamed to Acme Data')).toBeInTheDocument()
    expect(await screen.findByText(/Could not read the new name back/)).toBeInTheDocument()
    expect(screen.queryByText('Failed to fetch')).toBeNull()
  })

  it('will not save a blank name', () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    renderPage()
    fireEvent.change(screen.getByRole('textbox', { name: 'Name' }), { target: { value: '   ' } })
    expect(screen.getByRole('button', { name: 'Save name' })).toBeDisabled()
  })

  it('marks the name required and says why Save name is disabled', () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    renderPage()
    const field = screen.getByRole('textbox', { name: 'Name' })
    const save = screen.getByRole('button', { name: 'Save name' })
    expect(field).toBeRequired()
    expect(save).toHaveAccessibleDescription('Change the name to save it.')
    fireEvent.change(field, { target: { value: ' ' } })
    expect(save).toHaveAccessibleDescription('Enter a name.')
    fireEvent.change(field, { target: { value: 'Acme' } })
    expect(save).toBeEnabled()
    expect(save).not.toHaveAccessibleDescription()
  })

  it('shows the server s reason and keeps what was typed', async () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    vi.spyOn(api, 'renameOrganization').mockRejectedValue(new ApiError(403, 'Missing permission'))
    renderPage()
    fireEvent.change(screen.getByRole('textbox', { name: 'Name' }), { target: { value: 'Acme' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save name' }))
    expect(await screen.findByText('Missing permission')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('Acme')
  })
})

describe('Organization cloud credentials', () => {
  it('lists each credential: its cloud, what it signs in as, and who may use it', async () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    stubCredentials([
      credential(),
      credential({
        id: 'c2',
        name: 'prod-aws',
        provider: 'aws',
        settings: { access_key_id: 'AKIAIOSFODNN7EXAMPLE', region: 'eu-west-1' },
        access_teams: ['r1'],
      }),
      credential({ id: 'c3', name: 'open', access_teams: null }),
    ])
    renderPage()
    const azure = (await screen.findByRole('link', { name: 'prod-azure' })).closest('tr')!
    expect(within(azure).getByText('Microsoft Azure')).toBeInTheDocument()
    expect(within(azure).getByText('aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee')).toBeInTheDocument()
    expect(within(azure).getByText('Admins only')).toBeInTheDocument()
    const aws = screen.getByRole('link', { name: 'prod-aws' }).closest('tr')!
    expect(within(aws).getByText('AKIAIOSFODNN7EXAMPLE')).toBeInTheDocument()
    expect(within(aws).getByText('Admins, Operators')).toBeInTheDocument()
    expect(
      within(screen.getByRole('link', { name: 'open' }).closest('tr')!).getByText(
        'Everyone who can create connections',
      ),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'New cloud credential' })).toHaveAttribute(
      'href',
      '/admin/organization/cloud-credentials/new',
    )
  })

  it('says when the team names could not be read, rather than showing ids silently', async () => {
    // #143: the fetch was .catch(() => {}).
    signInAs('ADMIN')
    vi.spyOn(api, 'cloudCredentialAccessTeams').mockRejectedValue(new ApiError(500, 'boom'))
    renderPage()
    expect(await screen.findByText(/the team names/)).toHaveClass('error')
  })

  it('puts New cloud credential by the credentials, not above the name form', async () => {
    signInAs('ADMIN')
    renderPage()
    const link = await screen.findByRole('link', { name: 'New cloud credential' })
    // In the credentials' card, the last of its toolbar.
    expect(link.closest('.list-card')).toHaveTextContent('Signs in as')
    expect(link.closest('.page-head')).toBeNull()
  })

  it('opens a credential from anywhere on its row, as every list does', async () => {
    // #141: only its name was a link; the row wasn't clickable.
    signInAs('ADMIN')
    stubCredentials([credential()])
    render(
      <MemoryRouter initialEntries={['/admin/organization']}>
        <ToastProvider>
          <Routes>
            <Route path="/admin/organization" element={<Organization />} />
            <Route path="/admin/organization/cloud-credentials/:id" element={<p>credential page</p>} />
          </Routes>
        </ToastProvider>
      </MemoryRouter>,
    )
    const row = (await screen.findByRole('link', { name: 'prod-azure' })).closest('tr')!
    fireEvent.click(within(row).getByText('Microsoft Azure'))
    expect(await screen.findByText('credential page')).toBeInTheDocument()
  })

  it('says what a credential is for when there are none', async () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    renderPage()
    expect(await screen.findByText('No cloud credentials')).toBeInTheDocument()
  })

  it('tests a sign-in and says as whom', async () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    stubCredentials([credential()])
    const test = vi
      .spyOn(api, 'testCloudCredential')
      .mockResolvedValue({ ok: true, identity: 'App aaaa in directory contoso', error: null })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Test prod-azure' }))
    expect(
      await screen.findByText('prod-azure: signed in as App aaaa in directory contoso'),
    ).toBeInTheDocument()
    expect(test).toHaveBeenCalledWith('c1')
  })

  it('reports a refused sign-in with the cloud s reason', async () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    stubCredentials([credential()])
    vi.spyOn(api, 'testCloudCredential').mockResolvedValue({
      ok: false,
      identity: null,
      error: 'Microsoft Entra refused the sign-in: AADSTS7000215: Invalid client secret provided.',
    })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Test prod-azure' }))
    expect(await screen.findByText(/AADSTS7000215/)).toBeInTheDocument()
  })

  it('deletes only after naming it in the confirmation', async () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    stubCredentials([credential()])
    const del = vi.spyOn(api, 'deleteCloudCredential').mockResolvedValue(undefined)
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Delete prod-azure' }))
    const dialog = screen.getByRole('dialog', { name: 'Delete cloud credential' })
    expect(dialog).toHaveTextContent('prod-azure')
    expect(del).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(del).toHaveBeenCalledWith('c1'))
  })

  it('keeps the delete dialog open with the connections that use the credential', async () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    stubCredentials([credential()])
    vi.spyOn(api, 'deleteCloudCredential').mockRejectedValue(
      new ApiError(409, 'Used by connections: orders-db. Give them another sign-in first.'),
    )
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Delete prod-azure' }))
    const dialog = screen.getByRole('dialog', { name: 'Delete cloud credential' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/Used by connections: orders-db/)
  })

  it('shows only the credentials to someone who may see them but not rename', async () => {
    signInAs(['cloud_credentials:view'])
    stubCredentials([credential()])
    renderPage()
    expect(await screen.findByRole('link', { name: 'prod-azure' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save name' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Test prod-azure' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Delete prod-azure' })).toBeNull()
    expect(screen.queryByRole('link', { name: 'New cloud credential' })).toBeNull()
  })

  it('shows only the name to someone who may rename but not see credentials', () => {
    signInAs(['organization:update'], { tenant_name: 'default' })
    const list = vi.spyOn(api, 'listCloudCredentials')
    renderPage()
    expect(screen.getByRole('button', { name: 'Save name' })).toBeInTheDocument()
    expect(screen.queryByText('Cloud credentials')).toBeNull()
    expect(list).not.toHaveBeenCalled()
  })
})

describe('Organization secret stores', () => {
  it('lists each store with its vault, sign-in, what it gives out and who can use it', async () => {
    signInAs('ADMIN')
    stubStores([
      store(),
      store({
        id: 's2',
        name: 'Shared',
        sign_in: 'credential',
        cloud_credential: { id: 'c1', name: 'prod-azure', provider: 'azure' },
        allowed_names: ['*'],
        access_teams: null,
      }),
    ])
    renderPage()
    const row = (await screen.findByRole('link', { name: 'Prod vault' })).closest('tr')!
    expect(row).toHaveTextContent('prod-vault')
    expect(row).toHaveTextContent("The host's identity")
    expect(row).toHaveTextContent('db-*, warehouse-password')
    expect(row).toHaveTextContent('Admins, Analysts')
    const shared = screen.getByRole('link', { name: 'Shared' }).closest('tr')!
    expect(shared).toHaveTextContent('prod-azure')
    expect(shared).toHaveTextContent('Every secret')
    expect(shared).toHaveTextContent('Everyone who can edit connections')
  })

  it('is hidden from someone who may not see secret stores', async () => {
    signInAs('ADMIN', {
      permissions: ['organization:update', 'cloud_credentials:view'],
    })
    const list = vi.spyOn(api, 'listSecretStores')
    renderPage()
    await screen.findByRole('heading', { level: 2, name: 'Cloud credentials' })
    expect(screen.queryByRole('heading', { level: 2, name: 'Secret stores' })).not.toBeInTheDocument()
    expect(list).not.toHaveBeenCalled()
  })

  it('tests a sign-in, reading a named secret as proof', async () => {
    signInAs('ADMIN')
    stubStores([store()])
    const test = vi
      .spyOn(api, 'testSecretStore')
      .mockResolvedValue({ ok: true, read: 'db-pass', error: null })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Test Prod vault' }))
    const dialog = within(screen.getByRole('dialog', { name: 'Test Prod vault' }))
    fireEvent.change(dialog.getByLabelText('Secret to read'), { target: { value: 'db-pass' } })
    fireEvent.click(dialog.getByRole('button', { name: 'Test sign-in' }))
    expect(await screen.findByText('Prod vault: signed in and read db-pass')).toBeInTheDocument()
    expect(test).toHaveBeenCalledWith('s1', 'db-pass')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('keeps a failed test in its dialog, with the reason', async () => {
    signInAs('ADMIN')
    stubStores([store()])
    vi.spyOn(api, 'testSecretStore').mockResolvedValue({
      ok: false,
      read: null,
      error: "The store doesn't give out the secret 'other'",
    })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Test Prod vault' }))
    fireEvent.click(screen.getByRole('button', { name: 'Test sign-in' }))
    expect(await screen.findByRole('alert')).toHaveTextContent("doesn't give out the secret 'other'")
    expect(screen.getByRole('dialog', { name: 'Test Prod vault' })).toBeInTheDocument()
  })

  it('keeps a refused delete in the dialog, naming the connections that read from it', async () => {
    signInAs('ADMIN')
    stubStores([store()])
    vi.spyOn(api, 'deleteSecretStore').mockRejectedValue(
      new ApiError(409, 'Connections read a secret from it: prod-pg. Give them another secret first.'),
    )
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Delete Prod vault' }))
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('prod-pg')
  })
})
