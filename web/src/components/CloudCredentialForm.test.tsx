import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import CloudCredentialForm from './CloudCredentialForm'
import { api, ApiError, type CloudCredential } from '../api/client'
import { signInAs } from '../test/signIn'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())
beforeEach(() => {
  vi.spyOn(api, 'cloudCredentialAccessTeams').mockResolvedValue([
    { key: 'team-1', name: 'Analysts' },
    { key: 'r1', name: 'Operators' },
  ])
})

const AZURE = { directory_id: 'contoso.onmicrosoft.com', client_id: 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee' }
const existing = (over: Partial<CloudCredential> = {}): CloudCredential => ({
  id: 'c1',
  name: 'prod-azure',
  provider: 'azure',
  settings: AZURE,
  access_teams: [],
  created_at: '2026-10-26T10:00:00Z',
  updated_at: '2026-10-26T10:00:00Z',
  ...over,
})

const renderForm = (props: { existing?: CloudCredential; onDone?: () => void } = {}) =>
  render(
    <ToastProvider>
      <CloudCredentialForm onDone={props.onDone ?? (() => {})} existing={props.existing} />
    </ToastProvider>,
  )

// A required field's label ends with a mark that isn't part of its name.
const field = (label: string) =>
  screen.getByLabelText(new RegExp(`^${label.replace(/[()]/g, '\\$&')}( \\*)?$`))
const type = (label: string, value: string) => fireEvent.change(field(label), { target: { value } })

describe('CloudCredentialForm', () => {
  it('adds an Azure credential for admins only by default', async () => {
    signInAs('ADMIN')
    const create = vi.spyOn(api, 'createCloudCredential').mockResolvedValue(existing())
    const onDone = vi.fn()
    renderForm({ onDone })
    const save = screen.getByRole('button', { name: 'Add credential' })
    expect(save).toBeDisabled()
    type('Name', ' prod-azure ')
    type('Directory (tenant) ID', AZURE.directory_id)
    type('Application (client) ID', AZURE.client_id)
    type('Client secret', 's3cret')
    expect(screen.getByRole('radio', { name: /Admins and the teams ticked/ })).toBeChecked()
    expect(await screen.findByText('With none ticked, only admins can use it.')).toBeInTheDocument()
    fireEvent.click(save)
    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({
        name: 'prod-azure',
        provider: 'azure',
        settings: AZURE,
        secret: 's3cret',
        access_teams: [],
      }),
    )
    await waitFor(() => expect(onDone).toHaveBeenCalled())
  })

  it('asks AWS for its own fields, with the role optional', async () => {
    signInAs('ADMIN')
    const create = vi.spyOn(api, 'createCloudCredential').mockResolvedValue(existing())
    renderForm()
    fireEvent.click(screen.getByRole('radio', { name: /Amazon Web Services/ }))
    expect(screen.queryByLabelText('Client secret')).toBeNull()
    type('Name', 'prod-aws')
    type('Access key ID', 'AKIAIOSFODNN7EXAMPLE')
    type('Region', 'eu-west-1')
    type('Secret access key', 'aws-secret')
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Operators' }))
    fireEvent.click(screen.getByRole('button', { name: 'Add credential' }))
    await waitFor(() =>
      expect(create).toHaveBeenCalledWith({
        name: 'prod-aws',
        provider: 'aws',
        settings: { access_key_id: 'AKIAIOSFODNN7EXAMPLE', region: 'eu-west-1', role_arn: '' },
        secret: 'aws-secret',
        access_teams: ['r1'],
      }),
    )
  })

  it('drops the secret typed for one cloud when the other is chosen', () => {
    signInAs('ADMIN')
    renderForm()
    type('Client secret', 'azure-secret')
    fireEvent.click(screen.getByRole('radio', { name: /Amazon Web Services/ }))
    expect(screen.getByLabelText(/^Secret access key/)).toHaveValue('')
  })

  // After both radios, the boxes read as part of "Everyone who can create connections".
  it('lists the teams under the choice they belong to', async () => {
    signInAs('ADMIN')
    renderForm()
    const restricted = screen.getByRole('radio', { name: /Admins and the teams ticked/ })
    const everyone = screen.getByRole('radio', { name: /Everyone who can create connections/ })
    const roles = await screen.findByRole('group', { name: 'Teams that can use it' })
    expect(restricted.compareDocumentPosition(roles) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(roles.compareDocumentPosition(everyone) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('opens a credential to everyone only when asked', async () => {
    signInAs('ADMIN')
    const create = vi.spyOn(api, 'createCloudCredential').mockResolvedValue(existing())
    renderForm()
    type('Name', 'open')
    type('Directory (tenant) ID', AZURE.directory_id)
    type('Application (client) ID', AZURE.client_id)
    type('Client secret', 's3cret')
    fireEvent.click(screen.getByRole('radio', { name: /Everyone who can create connections/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Add credential' }))
    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ access_teams: null })))
  })

  it('keeps the stored secret on edit', async () => {
    signInAs('ADMIN')
    const update = vi.spyOn(api, 'updateCloudCredential').mockResolvedValue(existing())
    renderForm({ existing: existing() })
    expect(screen.getByText('Microsoft Azure')).toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: /Amazon Web Services/ })).toBeNull()
    expect(screen.getByLabelText('Client secret')).toHaveAttribute('placeholder', '•••••••• unchanged')
    type('Name', 'renamed')
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith('c1', { name: 'renamed', settings: AZURE, access_teams: [] }),
    )
  })

  it('asks for the secret again once the client id changes', () => {
    signInAs('ADMIN')
    renderForm({ existing: existing() })
    type('Application (client) ID', 'ffffffff-bbbb-cccc-dddd-eeeeeeeeeeee')
    expect(screen.getByText(/Re-enter the client secret/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeDisabled()
    type('Client secret', 'new-secret')
    expect(screen.getByRole('button', { name: 'Save changes' })).toBeEnabled()
  })

  it('names each field by its label alone, with its help as a description', () => {
    signInAs('ADMIN')
    renderForm()
    const field = screen.getByRole('textbox', { name: 'Directory (tenant) ID' })
    expect(field).toHaveAccessibleDescription(/Microsoft Entra directory/)
  })

  it('keeps what was typed and shows the server s reason when refused', async () => {
    signInAs('ADMIN')
    vi.spyOn(api, 'createCloudCredential').mockRejectedValue(
      new ApiError(400, 'client_id must be the application (client) id, a GUID'),
    )
    renderForm()
    type('Name', 'prod')
    type('Directory (tenant) ID', AZURE.directory_id)
    type('Application (client) ID', 'nope')
    type('Client secret', 's3cret')
    fireEvent.click(screen.getByRole('button', { name: 'Add credential' }))
    expect(await screen.findByText(/must be the application \(client\) id/)).toBeInTheDocument()
    expect(field('Application (client) ID')).toHaveValue('nope')
  })

  it('marks what is required and says which field is still missing', () => {
    // #314: Add credential stayed disabled until every field was filled, none marked or named.
    signInAs('ADMIN')
    renderForm()
    const add = screen.getByRole('button', { name: 'Add credential' })
    expect(add).toBeDisabled()
    expect(add).toHaveAccessibleDescription('Give the credential a name.')
    expect(screen.getByRole('textbox', { name: 'Name' })).toBeRequired()
    type('Name', 'prod')
    expect(add).toHaveAccessibleDescription('Enter the Directory (tenant) ID.')
    type('Directory (tenant) ID', 'contoso.onmicrosoft.com')
    type('Application (client) ID', 'app-1')
    expect(add).toHaveAccessibleDescription('Enter the Client secret.')
    type('Client secret', 's3cret')
    expect(add).toBeEnabled()
    expect(add).not.toHaveAccessibleDescription()
  })

  it('is read-only to someone who may only see credentials', () => {
    signInAs(['cloud_credentials:view'])
    renderForm({ existing: existing() })
    expect(screen.getByText('You can see this credential but not change it.')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Name' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Save changes' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Back to organization' })).toBeInTheDocument()
  })
})
