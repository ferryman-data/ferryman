import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Login from './Login'
import * as auth from './AuthContext'

afterEach(() => vi.restoreAllMocks())

function setup(login = vi.fn().mockResolvedValue(undefined), signedOutReason: string | null = null) {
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
    expect(screen.getByText('Ferry data between systems, on a schedule you trust.')).toBeInTheDocument()
  })

  it('explains why the user was signed out', () => {
    setup(undefined, 'Your session ended. Sign in again.')
    expect(screen.getByRole('status')).toHaveTextContent('Your session ended. Sign in again.')
  })

  it('passes the typed credentials to login', async () => {
    const login = setup()
    type('Email', 'a@b.com')
    type('Password', 'hunter2')
    submit()
    await waitFor(() => expect(login).toHaveBeenCalledWith('a@b.com', 'hunter2'))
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

  it('draws the water behind the card, hidden from assistive tech', () => {
    setup()
    const waves = document.querySelector('svg.login-waves')!
    expect(waves).toHaveAttribute('aria-hidden', 'true')
    expect(waves.querySelectorAll('path').length).toBe(4)
  })
})
