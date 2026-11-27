import { act, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthProvider, useAuth } from './AuthContext'
import contract from './permissions.contract.json'
import { api, ApiError, type Account, type User } from '../api/client'
import { loadTheme } from '../theme'

afterEach(() => vi.restoreAllMocks())

const admin: User = {
  id: 'u1',
  email: 'a@b.com',
  tenant_id: 't1',
  role: 'ADMIN',
  role_name: 'ADMIN',
  tenant_name: 'Acme',
  organizations: [],
  permissions: contract.roles.ADMIN,
  theme: null,
  version: '0.0.0',
}

let ctx: ReturnType<typeof useAuth>
// Assigned outside the component: a component reassigning a module variable breaks the
// rules of hooks (react-hooks/globals).
const capture = (c: ReturnType<typeof useAuth>) => {
  ctx = c
}

function Probe() {
  const auth = useAuth()
  capture(auth)
  return (
    <div>
      <span data-testid="loading">{String(auth.loading)}</span>
      <span data-testid="user">{auth.user?.email ?? 'anonymous'}</span>
      <span data-testid="reason">{auth.signedOutReason ?? ''}</span>
      <span data-testid="choosing">{auth.choosing?.map((o) => o.name).join(',') ?? 'no'}</span>
    </div>
  )
}

const renderAuth = () =>
  render(
    <AuthProvider>
      <Probe />
    </AuthProvider>,
  )

// Signed in, in two organizations, and in neither yet.
const undecided: Account = {
  ...admin,
  tenant_id: null,
  tenant_name: null,
  role: null,
  role_name: null,
  permissions: [],
  organizations: [
    { id: 't1', name: 'Acme' },
    { id: 't2', name: 'Harbor' },
  ],
}

describe('AuthProvider organizations', () => {
  it('holds someone in several organizations as no user until they choose one', async () => {
    vi.spyOn(api, 'me').mockResolvedValue(undecided)
    const choose = vi.spyOn(api, 'chooseOrganization').mockResolvedValue({ ...admin, tenant_name: 'Harbor' })
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('choosing')).toHaveTextContent('Acme,Harbor'))
    expect(screen.getByTestId('user')).toHaveTextContent('anonymous')

    await act(() => ctx.chooseOrganization('t2'))
    expect(choose).toHaveBeenCalledWith('t2')
    expect(screen.getByTestId('user')).toHaveTextContent('a@b.com')
    expect(screen.getByTestId('choosing')).toHaveTextContent('no')
  })

  it('says a session ended when a 401 arrives before a choice was made', async () => {
    // Through the real client: its 401 handler is what ends the session, picker included.
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValueOnce({ ok: true, status: 200, json: async () => undecided } as Response)
        .mockResolvedValue({
          ok: false,
          status: 401,
          statusText: 'Unauthorized',
          headers: new Headers(),
          json: async () => ({ detail: 'Not authenticated' }),
        } as Response),
    )
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('choosing')).toHaveTextContent('Acme,Harbor'))
    await act(() => ctx.chooseOrganization('t2').catch(() => {}))
    expect(screen.getByTestId('choosing')).toHaveTextContent('no')
    expect(screen.getByTestId('user')).toHaveTextContent('anonymous')
    expect(screen.getByTestId('reason').textContent).toMatch(/session ended/)
    vi.unstubAllGlobals()
  })
})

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
    expect(screen.getByTestId('reason')).toHaveTextContent('')
  })

  it.each([
    ['unreachable', new Error('network down'), /network down/],
    ['failing', new ApiError(500, 'Internal Server Error'), /Internal Server Error/],
  ])('says so when the API is %s, instead of looking signed out', async (_name, failure, text) => {
    // Any /me failure showed the plain sign-in page, so a valid session looked like a
    // sign-out and the user had no way to tell the server was the problem.
    vi.spyOn(api, 'me').mockRejectedValue(failure)
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('loading')).toHaveTextContent('false'))
    expect(screen.getByTestId('reason')).toHaveTextContent(/Could not check your session/)
    expect(screen.getByTestId('reason')).toHaveTextContent(text)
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

describe('AuthProvider session loss', () => {
  it('signs the user out when any request comes back 401', async () => {
    // M-23: a session revoked mid-use (logout elsewhere, password reset, expiry) left a
    // signed-in shell where every page said "Not authenticated" and nothing went to login.
    vi.spyOn(api, 'me').mockResolvedValue(admin)
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('user').textContent).toBe('a@b.com'))
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        statusText: 'Unauthorized',
        json: async () => ({ detail: 'Not authenticated' }),
      } as Response),
    )
    await act(async () => {
      await api.listPipelines().catch(() => {})
    })
    expect(screen.getByTestId('user').textContent).toBe('anonymous')
    // UX-31: it dropped to a bare login screen with no word on why.
    expect(screen.getByTestId('reason').textContent).toMatch(/session ended/)
    vi.unstubAllGlobals()
  })

  it('signs the user out when the session ended by the time another organization was reported', async () => {
    // The real client, not a mocked `api.me`: the 409 makes the page read /me again, and that
    // read's 401 must end the session here, never leave the old organization's shell up.
    const answer = (status: number, headers: Record<string, string>, detail: string) =>
      ({
        ok: false,
        status,
        statusText: '',
        headers: new Headers(headers),
        json: async () => ({ detail }),
      }) as Response
    const fetched = vi
      .fn()
      .mockResolvedValueOnce({ ok: true, status: 200, json: async () => admin } as Response)
      .mockResolvedValueOnce(answer(409, { 'X-Ferryman-Organization': 't2' }, 'In another organization.'))
      .mockResolvedValue(answer(401, {}, 'Not authenticated'))
    vi.stubGlobal('fetch', fetched)
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('user').textContent).toBe('a@b.com'))
    await act(async () => {
      await api.listPipelines().catch(() => {})
    })
    await waitFor(() => expect(screen.getByTestId('user').textContent).toBe('anonymous'))
    expect(fetched.mock.calls[2][0]).toMatch(/\/me$/)
    expect(screen.getByTestId('reason').textContent).toMatch(/session ended/)
    vi.unstubAllGlobals()
  })

  it('gives no reason to a visitor who was never signed in, or who signed out', async () => {
    vi.spyOn(api, 'me').mockRejectedValue(new ApiError(401, 'Not authenticated'))
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('loading')).toHaveTextContent('false'))
    expect(screen.getByTestId('reason').textContent).toBe('')
  })

  it('says why after a password change, and a late 401 from a poll keeps that reason', async () => {
    // The change ends every session, this one included.
    vi.spyOn(api, 'me').mockResolvedValue(admin)
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('user').textContent).toBe('a@b.com'))
    act(() => ctx.passwordChanged())
    expect(screen.getByTestId('user').textContent).toBe('anonymous')
    expect(screen.getByTestId('reason').textContent).toBe(
      'Your password was changed. Sign in with the new one.',
    )
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        statusText: 'Unauthorized',
        json: async () => ({ detail: 'Not authenticated' }),
      } as Response),
    )
    await act(async () => {
      await api.listPipelines().catch(() => {})
    })
    expect(screen.getByTestId('reason').textContent).toBe(
      'Your password was changed. Sign in with the new one.',
    )
    vi.unstubAllGlobals()
  })
})

describe('AuthProvider theme', () => {
  const root = document.documentElement
  const clean = () => {
    localStorage.clear()
    root.removeAttribute('data-theme')
    loadTheme()
  }
  // A page loading in a browser that holds a choice.
  const loadedWith = (choice: string) => {
    localStorage.setItem('dr-theme-choice', choice)
    loadTheme()
  }
  beforeEach(clean)
  afterEach(clean)

  it("shows the account's theme when a session is adopted, over this browser's", async () => {
    // #524: the choice was this browser's alone.
    loadedWith('dark')
    vi.spyOn(api, 'me').mockResolvedValue({ ...admin, theme: 'LIGHT' })
    const save = vi.spyOn(api, 'updateMe')
    renderAuth()
    await waitFor(() => expect(root.getAttribute('data-theme')).toBe('light'))
    expect(localStorage.getItem('dr-theme-choice')).toBe('light')
    expect(save).not.toHaveBeenCalled()
  })

  it("shows the account's theme at a sign-in", async () => {
    vi.spyOn(api, 'me').mockRejectedValue(new ApiError(401, 'Not authenticated'))
    vi.spyOn(api, 'login').mockResolvedValue({ ...admin, theme: 'LIGHT' })
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('loading')).toHaveTextContent('false'))
    await act(() => ctx.login('a@b.com', 'pw'))
    expect(root.getAttribute('data-theme')).toBe('light')
  })

  it('gives an account with no theme the one this browser holds', async () => {
    loadedWith('light')
    vi.spyOn(api, 'me').mockResolvedValue(admin)
    const save = vi.spyOn(api, 'updateMe').mockResolvedValue({ ...admin, theme: 'LIGHT' })
    renderAuth()
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith({ theme: 'LIGHT', if_unset: true, account_id: 'u1' }),
    )
    expect(screen.getByTestId('user')).toHaveTextContent('a@b.com')
  })

  it('asks nothing when neither the account nor this browser holds a theme', async () => {
    vi.spyOn(api, 'me').mockResolvedValue(admin)
    const save = vi.spyOn(api, 'updateMe')
    renderAuth()
    await waitFor(() => expect(screen.getByTestId('loading')).toHaveTextContent('false'))
    expect(save).not.toHaveBeenCalled()
    expect(localStorage.getItem('dr-theme-choice')).toBeNull()
  })

  it('stays signed in when the account could not be given the theme', async () => {
    loadedWith('light')
    vi.spyOn(api, 'me').mockResolvedValue(admin)
    const save = vi.spyOn(api, 'updateMe').mockRejectedValue(new Error('network down'))
    renderAuth()
    await waitFor(() => expect(save).toHaveBeenCalled())
    expect(screen.getByTestId('user')).toHaveTextContent('a@b.com')
  })

  it('shows a chosen theme at once and keeps it with the account', async () => {
    vi.spyOn(api, 'me').mockResolvedValue({ ...admin, theme: 'DARK' })
    let saved: (a: Account) => void = () => {}
    const save = vi.spyOn(api, 'updateMe').mockReturnValue(new Promise((resolve) => (saved = resolve)))
    renderAuth()
    await waitFor(() => expect(root.getAttribute('data-theme')).toBe('dark'))

    let chosen: Promise<void> = Promise.resolve()
    act(() => {
      chosen = ctx.chooseTheme('light')
    })
    expect(root.getAttribute('data-theme')).toBe('light')
    await waitFor(() => expect(save).toHaveBeenCalledWith({ theme: 'LIGHT', account_id: 'u1' }))
    saved({ ...admin, theme: 'LIGHT' })
    await expect(chosen).resolves.toBeUndefined()
  })

  it('sends one choice after another, so the account ends on the last', async () => {
    vi.spyOn(api, 'me').mockResolvedValue({ ...admin, theme: 'DARK' })
    const answers: ((a: Account) => void)[] = []
    const save = vi
      .spyOn(api, 'updateMe')
      .mockImplementation(() => new Promise((resolve) => answers.push(resolve)))
    renderAuth()
    await waitFor(() => expect(root.getAttribute('data-theme')).toBe('dark'))

    void ctx.chooseTheme('light')
    const last = ctx.chooseTheme('system')
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save).toHaveBeenLastCalledWith({ theme: 'LIGHT', account_id: 'u1' })
    answers[0]({ ...admin, theme: 'LIGHT' })
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save).toHaveBeenLastCalledWith({ theme: 'SYSTEM', account_id: 'u1' })
    answers[1]({ ...admin, theme: 'SYSTEM' })
    await last
  })

  it('rejects, with the theme still shown, when the account could not keep it', async () => {
    vi.spyOn(api, 'me').mockResolvedValue({ ...admin, theme: 'DARK' })
    vi.spyOn(api, 'updateMe').mockRejectedValue(new Error('gateway timeout'))
    renderAuth()
    await waitFor(() => expect(root.getAttribute('data-theme')).toBe('dark'))
    await expect(ctx.chooseTheme('light')).rejects.toThrow('gateway timeout')
    expect(root.getAttribute('data-theme')).toBe('light')
  })

  it('keeps a choice made while a read of the account was out', async () => {
    // Review of #538: Light chosen, then a switch of organization answered with the account
    // as it was, and the page went back to dark with the account holding Light.
    vi.spyOn(api, 'me').mockResolvedValue({ ...admin, theme: 'DARK' })
    let saved: (a: Account) => void = () => {}
    vi.spyOn(api, 'updateMe').mockReturnValue(new Promise((resolve) => (saved = resolve)))
    let switched: (a: Account) => void = () => {}
    vi.spyOn(api, 'chooseOrganization').mockReturnValue(new Promise((resolve) => (switched = resolve)))
    renderAuth()
    await waitFor(() => expect(root.getAttribute('data-theme')).toBe('dark'))

    // Asked before the choice, answered while its save is out.
    const switching = ctx.chooseOrganization('t2')
    const chosen = ctx.chooseTheme('light')
    await act(async () => {
      switched({ ...admin, tenant_id: 't2', theme: 'DARK' })
      await switching
    })
    expect(root.getAttribute('data-theme')).toBe('light')

    // Asked while the save is out, answered after it.
    let read: (a: Account) => void = () => {}
    vi.mocked(api.me).mockReturnValue(new Promise((resolve) => (read = resolve)))
    const reloading = ctx.reload()
    saved({ ...admin, theme: 'LIGHT' })
    await chosen
    await act(async () => {
      read({ ...admin, theme: 'DARK' })
      await reloading
    })
    expect(root.getAttribute('data-theme')).toBe('light')

    // And a read asked once the save has answered is the account's word again.
    vi.mocked(api.me).mockResolvedValue({ ...admin, theme: 'DARK' })
    await act(() => ctx.reload())
    expect(root.getAttribute('data-theme')).toBe('dark')
  })

  it('never sends a waiting choice once its account has signed out', async () => {
    // Review of #538: a save still queued when another account signed in went with that
    // account's session, and set its theme.
    vi.spyOn(api, 'me').mockResolvedValue({ ...admin, theme: 'DARK' })
    vi.spyOn(api, 'logout').mockResolvedValue(undefined)
    vi.spyOn(api, 'login').mockResolvedValue({ ...admin, id: 'u2', email: 'b@b.com', theme: 'DARK' })
    let fail: (e: Error) => void = () => {}
    const save = vi.spyOn(api, 'updateMe').mockReturnValue(new Promise((_, reject) => (fail = reject)))
    renderAuth()
    await waitFor(() => expect(root.getAttribute('data-theme')).toBe('dark'))

    const first = ctx.chooseTheme('light').catch(() => {})
    const second = ctx.chooseTheme('system')
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    await act(() => ctx.logout())
    await act(() => ctx.login('b@b.com', 'pw'))
    fail(new Error('network down'))
    await first
    await second
    expect(save).toHaveBeenCalledTimes(1)
    // The account that signed in is shown its own theme, not held back by the other's saves.
    expect(root.getAttribute('data-theme')).toBe('dark')
    expect(screen.getByTestId('user')).toHaveTextContent('b@b.com')
  })

  it("takes the account's theme when its own offer came too late", async () => {
    // Review of #538: another browser chose for the account between this one's read and its
    // offer. The offer is refused by the server, and the answer is the account's choice.
    loadedWith('light')
    vi.spyOn(api, 'me').mockResolvedValue(admin)
    vi.spyOn(api, 'updateMe').mockResolvedValue({ ...admin, theme: 'DARK' })
    renderAuth()
    await waitFor(() => expect(root.getAttribute('data-theme')).toBe('dark'))
    expect(localStorage.getItem('dr-theme-choice')).toBe('dark')
  })

  it("shows the next account its theme though the last one's save ended meanwhile", async () => {
    // Review of #538: the save's end was counted after its account had signed out, which made
    // the sign-in asked before it look stale, and the page kept the last account's theme.
    vi.spyOn(api, 'me').mockResolvedValue({ ...admin, theme: 'DARK' })
    vi.spyOn(api, 'logout').mockResolvedValue(undefined)
    let saved: (a: Account) => void = () => {}
    vi.spyOn(api, 'updateMe').mockReturnValue(new Promise((resolve) => (saved = resolve)))
    let signedIn: (a: Account) => void = () => {}
    vi.spyOn(api, 'login').mockReturnValue(new Promise((resolve) => (signedIn = resolve)))
    renderAuth()
    await waitFor(() => expect(root.getAttribute('data-theme')).toBe('dark'))

    const chosen = ctx.chooseTheme('light')
    await act(() => ctx.logout())
    const signingIn = ctx.login('b@b.com', 'pw')
    saved({ ...admin, theme: 'LIGHT' })
    await chosen
    await act(async () => {
      signedIn({ ...admin, id: 'u2', email: 'b@b.com', theme: 'DARK' })
      await signingIn
    })
    expect(root.getAttribute('data-theme')).toBe('dark')
    expect(localStorage.getItem('dr-theme-choice')).toBe('dark')
  })

  it("keeps a newer read of the account over its own offer's late answer", async () => {
    // Review of #538: the offer was taken, another browser then chose Dark, a read here brought
    // Dark, and the offer's answer, arriving last, put Light back.
    loadedWith('light')
    vi.spyOn(api, 'me').mockResolvedValue(admin)
    let offered: (a: Account) => void = () => {}
    const save = vi.spyOn(api, 'updateMe').mockReturnValue(new Promise((resolve) => (offered = resolve)))
    renderAuth()
    await waitFor(() => expect(save).toHaveBeenCalled())

    vi.mocked(api.me).mockResolvedValue({ ...admin, theme: 'DARK' })
    await act(() => ctx.reload())
    expect(root.getAttribute('data-theme')).toBe('dark')
    await act(async () => {
      offered({ ...admin, theme: 'LIGHT' })
      await Promise.resolve()
    })
    expect(root.getAttribute('data-theme')).toBe('dark')
    expect(localStorage.getItem('dr-theme-choice')).toBe('dark')
  })
})
