import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import KeysMadeBy from './KeysMadeBy'
import { api, type ApiKey } from '../api/client'
import { signInAs } from '../test/signIn'

afterEach(() => vi.restoreAllMocks())

const key = (over: Partial<ApiKey>): ApiKey => ({
  id: 'k',
  name: 'ci',
  prefix: 'drk_abcdefgh',
  permissions: ['runs:view'],
  created_by: 'leaver@x.dev',
  created_by_id: 'u2',
  created_at: '2026-10-01T00:00:00Z',
  expires_at: '2027-01-01T00:00:00Z',
  last_used_at: null,
  expired: false,
  connection_ids: [],
  allowed_ips: [],
  ...over,
})

const renderNote = (userId = 'u2') =>
  render(
    <MemoryRouter>
      <KeysMadeBy userId={userId} />
    </MemoryRouter>,
  )

describe('KeysMadeBy', () => {
  it("names the user's working keys and links to them", async () => {
    signInAs('ADMIN')
    vi.spyOn(api, 'listApiKeys').mockResolvedValue([
      key({ id: 'a', name: 'ci-deploy' }),
      key({ id: 'b', name: 'nightly' }),
      key({ id: 'c', name: 'old', expired: true }),
      key({ id: 'd', name: 'someone-else', created_by_id: 'u9' }),
    ])
    renderNote()
    expect(await screen.findByText('ci-deploy, nightly')).toBeInTheDocument()
    expect(screen.getByText(/Their API keys keep working/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Review them' })).toHaveAttribute(
      'href',
      '/admin/api-keys?created_by=u2',
    )
  })

  it('says nothing for a user who made no working key', async () => {
    signInAs('ADMIN')
    const list = vi.spyOn(api, 'listApiKeys').mockResolvedValue([key({ expired: true })])
    const { container } = renderNote()
    await vi.waitFor(() => expect(list).toHaveBeenCalled())
    await Promise.resolve()
    expect(container).toBeEmptyDOMElement()
  })

  it('warns in general terms to someone who may not see keys, without asking for them', () => {
    signInAs(['users:view', 'users:delete'])
    const list = vi.spyOn(api, 'listApiKeys')
    renderNote()
    expect(
      screen.getByText(/keep working; someone who can see API keys should review them/),
    ).toBeInTheDocument()
    expect(list).not.toHaveBeenCalled()
  })

  it('still warns, with the way to review them, when the keys could not be loaded', async () => {
    signInAs('ADMIN')
    vi.spyOn(api, 'listApiKeys').mockRejectedValue(new Error('down'))
    renderNote()
    expect(await screen.findByText(/Any API keys this user created keep working/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Review them' })).toHaveAttribute(
      'href',
      '/admin/api-keys?created_by=u2',
    )
  })
})
