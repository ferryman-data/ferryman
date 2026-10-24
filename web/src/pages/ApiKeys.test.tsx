import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import ApiKeys from './ApiKeys'
import { api, type ApiKey, type PermissionInfo } from '../api/client'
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
  created_at: '2026-10-24T10:00:00Z',
  expires_at: inDays(90),
  last_used_at: null,
  expired: false,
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

const renderPage = () =>
  render(
    <MemoryRouter>
      <ToastProvider>
        <ApiKeys />
      </ToastProvider>
    </MemoryRouter>,
  )

const rowOf = async (name: string) => (await screen.findByText(name, { selector: 'td.grow' })).closest('tr')!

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

  it('creates a key, ticking what a permission needs, and shows the key once', async () => {
    signInAs('ADMIN')
    stub([])
    const create = vi.spyOn(api, 'createApiKey').mockResolvedValue({
      ...key({ name: 'ci' }),
      token: 'drk_the-whole-secret-key',
    })
    renderPage()
    fireEvent.click(screen.getByRole('button', { name: '+ New key' }))
    const create_ = screen.getByRole('button', { name: 'Create key' })
    expect(create_).toBeDisabled()
    expect(screen.getByText('Name the key.')).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: ' ci ' } })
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
      }),
    )
    const dialog = await screen.findByRole('dialog', { name: 'Copy your new API key' })
    expect(within(dialog).getByLabelText('New API key')).toHaveValue('drk_the-whole-secret-key')
    expect(within(dialog).queryByRole('button', { name: 'Cancel' })).toBeNull()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Done' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByDisplayValue('drk_the-whole-secret-key')).toBeNull()
  })

  it('takes a custom expiry of 1 to 365 days', async () => {
    signInAs('ADMIN')
    stub([])
    renderPage()
    fireEvent.click(screen.getByRole('button', { name: '+ New key' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'ci' } })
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
    fireEvent.click(screen.getByRole('button', { name: '+ New key' }))
    expect(await screen.findByLabelText('Delete pipelines')).toBeDisabled()
    expect(screen.getByLabelText('See run history')).toBeEnabled()
  })

  it('reports a refused create in the form', async () => {
    signInAs('ADMIN')
    stub([])
    vi.spyOn(api, 'createApiKey').mockRejectedValue(new Error('An API key named ci already exists'))
    renderPage()
    fireEvent.click(screen.getByRole('button', { name: '+ New key' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'ci' } })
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

  it('hides create and revoke from someone who may only look', async () => {
    signInAs(['api_keys:view'])
    stub()
    const permissions = vi.spyOn(api, 'apiKeyPermissions')
    renderPage()
    await rowOf('ci-deploy')
    expect(screen.queryByRole('button', { name: '+ New key' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Revoke ci-deploy' })).toBeNull()
    expect(permissions).not.toHaveBeenCalled()
  })
})
