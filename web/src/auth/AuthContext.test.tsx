import { act, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AuthProvider, useAuth } from './AuthContext'
import { api, ApiError, type User } from '../api/client'

afterEach(() => vi.restoreAllMocks())

const admin: User = { id: 'u1', email: 'a@b.com', tenant_id: 't1', role: 'ADMIN' }

let ctx: ReturnType<typeof useAuth>

function Probe() {
  ctx = useAuth()
  return (
    <div>
      <span data-testid="loading">{String(ctx.loading)}</span>
      <span data-testid="user">{ctx.user?.email ?? 'anonymous'}</span>
    </div>
  )
}

const renderAuth = () =>
  render(
    <AuthProvider>
      <Probe />
    </AuthProvider>,
  )

describe('AuthProvider bootstrap', () => {
  it('adopts an existing session', async () => {
    vi.spyOn(api, 'me').mockResolvedValue(admin)
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('loading')).toHaveTextContent('false'))
    expect(screen.getByTestId('user')).toHaveTextContent('a@b.com')
  })

  it('treats a 401 as signed out rather than an error', async () => {
    vi.spyOn(api, 'me').mockRejectedValue(new ApiError(401, 'Not authenticated'))
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('loading')).toHaveTextContent('false'))
    expect(screen.getByTestId('user')).toHaveTextContent('anonymous')
  })

  it('still finishes loading when the API is unreachable', async () => {
    // Otherwise the app would sit on its loading screen forever with the backend down.
    vi.spyOn(api, 'me').mockRejectedValue(new Error('network down'))
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('loading')).toHaveTextContent('false'))
    expect(screen.getByTestId('user')).toHaveTextContent('anonymous')
  })
})

describe('AuthProvider login and logout', () => {
  it('stores the user returned by login', async () => {
    vi.spyOn(api, 'me').mockRejectedValue(new ApiError(401, 'nope'))
    const login = vi.spyOn(api, 'login').mockResolvedValue(admin)
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('loading')).toHaveTextContent('false'))

    await act(async () => {
      await ctx.login('a@b.com', 'pw')
    })
    expect(login).toHaveBeenCalledWith('a@b.com', 'pw')
    expect(screen.getByTestId('user')).toHaveTextContent('a@b.com')
  })

  it('propagates a failed login and leaves the user signed out', async () => {
    vi.spyOn(api, 'me').mockRejectedValue(new ApiError(401, 'nope'))
    vi.spyOn(api, 'login').mockRejectedValue(new ApiError(401, 'Invalid credentials'))
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('loading')).toHaveTextContent('false'))

    await expect(ctx.login('a@b.com', 'wrong')).rejects.toThrow('Invalid credentials')
    expect(screen.getByTestId('user')).toHaveTextContent('anonymous')
  })

  it('clears the user on logout', async () => {
    vi.spyOn(api, 'me').mockResolvedValue(admin)
    vi.spyOn(api, 'logout').mockResolvedValue(undefined)
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('user')).toHaveTextContent('a@b.com'))

    await act(async () => {
      await ctx.logout()
    })
    expect(screen.getByTestId('user')).toHaveTextContent('anonymous')
  })

  it('keeps the user signed in if logout fails server-side', async () => {
    // Clearing locally would strand a still-valid cookie, so the state must not change.
    vi.spyOn(api, 'me').mockResolvedValue(admin)
    vi.spyOn(api, 'logout').mockRejectedValue(new Error('boom'))
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('user')).toHaveTextContent('a@b.com'))

    await expect(ctx.logout()).rejects.toThrow('boom')
    expect(screen.getByTestId('user')).toHaveTextContent('a@b.com')
  })
})

describe('useAuth', () => {
  it('refuses to be used outside the provider', () => {
    const quiet = vi.spyOn(console, 'error').mockImplementation(() => {})
    expect(() => render(<Probe />)).toThrow(/within AuthProvider/)
    quiet.mockRestore()
  })
})
