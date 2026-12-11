import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SecretStoreForm from './SecretStoreForm'
import { api, ApiError, type SecretStore } from '../api/client'
import { signInAs } from '../test/signIn'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())
beforeEach(() => {
  vi.spyOn(api, 'secretStoreAccessTeams').mockResolvedValue([{ key: 'team-1', name: 'Analysts' }])
  vi.spyOn(api, 'secretStoreCloudCredentials').mockResolvedValue([
    { id: 'c1', name: 'prod-azure', provider: 'azure' },
  ])
})

const existing = (over: Partial<SecretStore> = {}): SecretStore => ({
  id: 's1',
  name: 'Prod vault',
  type: 'azure_key_vault',
  settings: { vault: 'prod-vault' },
  sign_in: 'host',
  cloud_credential: null,
  allowed_names: ['db-*'],
  access_teams: [],
  connections: [],
  created_at: '2026-12-11T10:00:00Z',
  updated_at: '2026-12-11T10:00:00Z',
  ...over,
})

const renderForm = (props: { existing?: SecretStore; onDone?: () => void } = {}) =>
  render(
    <ToastProvider>
      <SecretStoreForm onDone={props.onDone ?? (() => {})} existing={props.existing} />
    </ToastProvider>,
  )

// A required field's label ends with a mark that isn't part of its name.
const field = (label: string) => screen.getByLabelText(new RegExp(`^${label}( \\*)?$`))
const type = (label: string, value: string) => fireEvent.change(field(label), { target: { value } })

describe('SecretStoreForm', () => {
  it("adds a store that signs in with the host's identity, for admins only by default", async () => {
    signInAs('ADMIN')
    const create = vi.spyOn(api, 'createSecretStore').mockResolvedValue(existing())
    const onDone = vi.fn()
    renderForm({ onDone })
    const save = screen.getByRole('button', { name: 'Add secret store' })
    expect(save).toBeDisabled()
    expect(screen.getByText('Give the secret store a name.')).toBeInTheDocument()
    type('Name', ' Prod vault ')
    expect(screen.getByText("Enter the key vault's name.")).toBeInTheDocument()
    type('Key vault name', 'prod-vault')
    expect(screen.getByRole('radio', { name: /The host's own identity/ })).toBeChecked()
    expect(screen.getByText('With none listed, no connection can read a secret from it.')).toBeInTheDocument()
    type('Secrets it gives out', 'db-*\nwarehouse-password')
    fireEvent.click(save)
    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({
        name: 'Prod vault',
        type: 'azure_key_vault',
        settings: { vault: 'prod-vault' },
        sign_in: 'host',
        cloud_credential_id: null,
        allowed_names: ['db-*', 'warehouse-password'],
        access_teams: [],
      }),
    )
    await waitFor(() => expect(onDone).toHaveBeenCalled())
  })

  it("sends the identity's client ID only with the host's identity", async () => {
    signInAs('ADMIN')
    const create = vi.spyOn(api, 'createSecretStore').mockResolvedValue(existing())
    renderForm()
    type('Name', 'Prod vault')
    type('Key vault name', 'prod-vault')
    type("Identity's client ID", 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee')
    fireEvent.click(screen.getByRole('radio', { name: /A cloud credential/ }))
    expect(screen.getByRole('button', { name: 'Add secret store' })).toBeDisabled()
    expect(screen.getByText('Choose a cloud credential.')).toBeInTheDocument()
    fireEvent.click(await screen.findByRole('combobox', { name: /Cloud credential/ }))
    fireEvent.click(await screen.findByRole('option', { name: 'prod-azure' }))
    fireEvent.click(screen.getByRole('button', { name: 'Add secret store' }))
    await waitFor(() => expect(create).toHaveBeenCalled())
    expect(create.mock.calls[0][0]).toMatchObject({
      settings: { vault: 'prod-vault' },
      sign_in: 'credential',
      cloud_credential_id: 'c1',
    })
  })

  it('shows a stored store, the connections that read from it, and saves a change', async () => {
    signInAs('ADMIN')
    const update = vi.spyOn(api, 'updateSecretStore').mockResolvedValue(existing())
    renderForm({
      existing: existing({
        sign_in: 'credential',
        // One the user may not give out: it stays chosen.
        cloud_credential: { id: 'c9', name: 'locked-azure', provider: 'azure' },
        access_teams: null,
        connections: ['prod-pg', 'warehouse'],
      }),
    })
    expect(field('Key vault name')).toHaveValue('prod-vault')
    expect(screen.getByText('Read by: prod-pg, warehouse.')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: /Everyone who can edit connections/ })).toBeChecked()
    expect(await screen.findByRole('combobox', { name: /Cloud credential/ })).toHaveTextContent(
      'locked-azure',
    )
    type('Secrets it gives out', '*')
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith('s1', {
        name: 'Prod vault',
        settings: { vault: 'prod-vault' },
        sign_in: 'credential',
        cloud_credential_id: 'c9',
        allowed_names: ['*'],
        access_teams: null,
      }),
    )
  })

  it("keeps the form and says the server's reason when a save is refused", async () => {
    signInAs('ADMIN')
    vi.spyOn(api, 'createSecretStore').mockRejectedValue(
      new ApiError(400, "vault must be the key vault's name"),
    )
    const onDone = vi.fn()
    renderForm({ onDone })
    type('Name', 'Prod vault')
    type('Key vault name', 'Not A Vault')
    fireEvent.click(screen.getByRole('button', { name: 'Add secret store' }))
    expect(await screen.findByRole('alert')).toHaveTextContent("vault must be the key vault's name")
    expect(onDone).not.toHaveBeenCalled()
  })

  it('is read-only without the permission to change stores', async () => {
    signInAs('ADMIN', { permissions: ['secret_stores:view'] })
    renderForm({ existing: existing() })
    expect(screen.getByText('You can see this secret store but not change it.')).toBeInTheDocument()
    expect(field('Name')).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Save changes' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Back to organization' })).toBeInTheDocument()
  })
})
