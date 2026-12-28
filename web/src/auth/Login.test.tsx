import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Login from './Login'
import * as auth from './AuthContext'
import { api, type SignInMethods } from '../api/client'

afterEach(() => {
  vi.restoreAllMocks()
  window.history.replaceState(null, '', '/')
})

function setup(
  login = vi.fn().mockResolvedValue(undefined),
  signedOutReason: string | null = null,
  methods: SignInMethods | Error = { password: 'all', sso: null },
) {
  const answer = vi.spyOn(api, 'signInMethods')
  if (methods instanceof Error) answer.mockRejectedValue(methods)
  else answer.mockResolvedValue(methods)
  vi.spyOn(auth, 'useAuth').mockReturnValue({
    user: null,
    loading: false,
    signedOutReason,
    login,
    logout: vi.fn(),
  } as never)
  render(<Login />)
  return login
}

const submit = () => fireEvent.submit(document.querySelector('form') as HTMLFormElement)
// By label: L-27 replaced placeholder-only inputs, which screen readers can't name reliably.
const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } })

describe('Login', () => {
  it('heads the card with the logo, named Ferryman for assistive tech, and the tagline', () => {
    setup()
    const heading = screen.getByRole('heading', { level: 1, name: 'Ferryman' })
    expect(heading.querySelector('svg.brand-logo')).toHaveAttribute('aria-hidden', 'true')
    // Said once: the picture beside the card, which repeats it, is hidden from assistive tech.
    expect(
      screen.getByText('Ferry data between systems, on a schedule you trust.', { ignore: '[aria-hidden] *' }),
    ).toBeInTheDocument()
  })

  it('explains why the user was signed out', () => {
    setup(undefined, 'Your session ended. Sign in again.')
    expect(screen.getByRole('status')).toHaveTextContent('Your session ended. Sign in again.')
    // The app's one notice, a mark in a ring on an outlined panel: never a box with a colored edge.
    expect(screen.getByRole('status')).toHaveClass('notice', 'warn')
  })

  it('passes the typed credentials to login', async () => {
    const login = setup()
    type('Email', 'a@b.com')
    type('Password', 'hunter2')
    submit()
    await waitFor(() => expect(login).toHaveBeenCalledWith('a@b.com', 'hunter2'))
  })

  it('leaves an address the browser would refuse to the server, which says what is wrong', () => {
    setup()
    expect(document.querySelector('form')).toHaveAttribute('novalidate')
  })

  it('shows the server message when login fails', async () => {
    setup(vi.fn().mockRejectedValue(new Error('Invalid credentials')))
    type('Email', 'a@b.com')
    type('Password', 'wrong')
    submit()
    expect(await screen.findByText('Invalid credentials')).toBeInTheDocument()
  })

  it('falls back to a generic message for a non-Error rejection', async () => {
    setup(vi.fn().mockRejectedValue('nope'))
    submit()
    expect(await screen.findByText('Login failed')).toBeInTheDocument()
  })

  it('disables the button while the request is in flight and restores it after', async () => {
    let release: () => void = () => {}
    setup(vi.fn().mockImplementation(() => new Promise<void>((r) => (release = r))))
    submit()

    await waitFor(() => expect(screen.getByRole('button')).toBeDisabled())
    expect(screen.getByRole('button')).toHaveTextContent('Signing in…')

    release()
    await waitFor(() => expect(screen.getByRole('button')).toBeEnabled())
  })

  it('clears a previous error when retrying', async () => {
    const login = vi.fn().mockRejectedValueOnce(new Error('Invalid credentials'))
    setup(login)
    submit()
    expect(await screen.findByText('Invalid credentials')).toBeInTheDocument()

    login.mockResolvedValueOnce(undefined)
    submit()
    await waitFor(() => expect(screen.queryByText('Invalid credentials')).toBeNull())
  })

  it('says its promise once to assistive tech, beside a picture hidden from it', () => {
    setup()
    const art = document.querySelector('.login-art')!
    expect(art).toHaveAttribute('aria-hidden', 'true')
    // The headline in the picture repeats the card's line, which is the one that is read.
    const line = 'Ferry data between systems, on a schedule you trust.'
    expect(art.querySelector('.login-headline')).toHaveTextContent(line)
    expect(document.querySelector('.login-card .login-tag')).toHaveTextContent(line)
    // Three sources, each with its line to the warehouse.
    expect(art.querySelectorAll('.login-node:not(.end)').length).toBe(3)
    expect(art.querySelectorAll('.login-stage path').length).toBe(3)
  })

  describe('with single sign-on', () => {
    const both: SignInMethods = { password: 'all', sso: 'Okta' }
    const limited: SignInMethods = { password: 'limited', sso: 'Okta' }

    it('offers the provider under the password form, landing back on this address', async () => {
      window.history.replaceState(null, '', '/runs?status=FAILED')
      setup(undefined, null, both)
      const link = await screen.findByRole('link', { name: 'Sign in with Okta' })
      expect(link).toHaveAttribute('href', '/api/auth/sso/start?next=%2Fruns%3Fstatus%3DFAILED')
      expect(screen.getByLabelText('Password')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument()
    })

    it('offers no provider when none is set up, or when the API could not say', async () => {
      setup(undefined, null, new Error('down'))
      await waitFor(() => expect(api.signInMethods).toHaveBeenCalled())
      expect(screen.queryByRole('link')).toBeNull()
      expect(screen.getByLabelText('Password')).toBeInTheDocument()
    })

    it('with passwords kept for a few accounts, leads with the provider and hides the form', async () => {
      setup(undefined, null, limited)
      expect(await screen.findByRole('link', { name: 'Sign in with Okta' })).toHaveClass('btn')
      expect(screen.queryByLabelText('Password')).toBeNull()
      expect(screen.queryByRole('button', { name: 'Sign in' })).toBeNull()
    })

    it('shows the form to someone who asks for it, and says who a password works for', async () => {
      const login = setup(undefined, null, limited)
      fireEvent.click(await screen.findByRole('button', { name: 'Sign in with a password' }))
      expect(screen.getByLabelText('Password')).toHaveAccessibleDescription(
        'A password works only for the accounts kept for when Okta is unavailable.',
      )
      // One primary action at a time: the provider's link steps back.
      expect(screen.getByRole('link', { name: 'Sign in with Okta' })).toHaveClass('btn-secondary')
      type('Email', 'admin@b.com')
      type('Password', 'hunter2')
      submit()
      await waitFor(() => expect(login).toHaveBeenCalledWith('admin@b.com', 'hunter2'))
    })

    it('explains a sign-on that signed nobody in, once, and drops its code from the address', async () => {
      window.history.replaceState(null, '', '/pipelines?sso_error=no_account&status=ACTIVE')
      setup(undefined, null, both)
      expect(await screen.findByRole('alert')).toHaveTextContent(
        'No Ferryman user has the email you signed in with. Ask an administrator to add you.',
      )
      expect(window.location.pathname + window.location.search).toBe('/pipelines?status=ACTIVE')
      expect(await screen.findByRole('link', { name: 'Sign in with Okta' })).toHaveAttribute(
        'href',
        '/api/auth/sso/start?next=%2Fpipelines%3Fstatus%3DACTIVE',
      )
    })

    it('shows that explanation with the form hidden too', async () => {
      window.history.replaceState(null, '', '/?sso_error=denied')
      setup(undefined, null, limited)
      expect(await screen.findByRole('alert')).toHaveTextContent('The sign-in was canceled.')
    })
  })
})
