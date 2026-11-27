import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ChooseOrganization from './ChooseOrganization'
import * as auth from './AuthContext'

afterEach(() => vi.restoreAllMocks())

const ORGANIZATIONS = [
  { id: 't1', name: 'Acme' },
  { id: 't2', name: 'Harbor' },
]

function setup(chooseOrganization = vi.fn().mockResolvedValue(undefined), logout = vi.fn()) {
  vi.spyOn(auth, 'useAuth').mockReturnValue({ chooseOrganization, logout } as never)
  render(<ChooseOrganization organizations={ORGANIZATIONS} />)
  return { chooseOrganization, logout }
}

describe('ChooseOrganization', () => {
  it('offers each of the user’s organizations under one heading', () => {
    setup()
    expect(screen.getByRole('heading', { level: 1, name: 'Choose an organization' })).toBeInTheDocument()
    const list = screen.getByRole('list', { name: 'Your organizations' })
    expect([...list.querySelectorAll('button')].map((b) => b.textContent)).toEqual(['Acme', 'Harbor'])
  })

  it('enters the one chosen, and says so while it does', async () => {
    let entered: () => void = () => {}
    const { chooseOrganization } = setup(vi.fn(() => new Promise<void>((done) => (entered = done))))
    fireEvent.click(screen.getByRole('button', { name: 'Harbor' }))
    expect(chooseOrganization).toHaveBeenCalledWith('t2')
    expect(screen.getByRole('button', { name: 'Opening Harbor…' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Acme' })).toBeDisabled()
    entered()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Harbor' })).toBeEnabled())
  })

  it('says why one could not be entered, and lets another be tried', async () => {
    setup(vi.fn().mockRejectedValue(new Error('Organization not found')))
    fireEvent.click(screen.getByRole('button', { name: 'Acme' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Organization not found')
    expect(screen.getByRole('button', { name: 'Harbor' })).toBeEnabled()
  })

  it('offers a way out without choosing', () => {
    const { logout } = setup(undefined, vi.fn().mockResolvedValue(undefined))
    fireEvent.click(screen.getByRole('button', { name: 'Sign out' }))
    expect(logout).toHaveBeenCalled()
  })
})
