import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import Organisation from './Organisation'
import { api, ApiError } from '../api/client'
import * as auth from '../auth/AuthContext'
import { signInAs } from '../test/signIn'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())

const renderPage = () =>
  render(
    <MemoryRouter>
      <ToastProvider>
        <Organisation />
      </ToastProvider>
    </MemoryRouter>,
  )

describe('Organisation page', () => {
  it('shows the current name and saves a new one, then reads it back', async () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    const reload = vi.fn().mockResolvedValue(undefined)
    vi.spyOn(auth, 'useAuth').mockReturnValue({ ...auth.useAuth(), reload })
    const rename = vi.spyOn(api, 'renameOrganisation').mockResolvedValue({ id: 't1', name: 'Acme Data' })
    renderPage()
    expect(screen.getByRole('heading', { level: 1, name: 'Organisation' })).toBeInTheDocument()
    const field = screen.getByLabelText('Name')
    expect(field).toHaveValue('default')
    const save = screen.getByRole('button', { name: 'Save name' })
    expect(save).toBeDisabled()
    fireEvent.change(field, { target: { value: '  Acme Data ' } })
    expect(save).toHaveAttribute('type', 'submit')
    fireEvent.submit(field.closest('form')!)
    await waitFor(() => expect(rename).toHaveBeenCalledWith('Acme Data'))
    await waitFor(() => expect(reload).toHaveBeenCalled())
    expect(await screen.findByText('Organisation renamed to Acme Data')).toBeInTheDocument()
  })

  it('will not save a blank name', () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    renderPage()
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: '   ' } })
    expect(screen.getByRole('button', { name: 'Save name' })).toBeDisabled()
  })

  it('shows the server s reason and keeps what was typed', async () => {
    signInAs('ADMIN', { tenant_name: 'default' })
    vi.spyOn(api, 'renameOrganisation').mockRejectedValue(new ApiError(403, 'Missing permission'))
    renderPage()
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Acme' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save name' }))
    expect(await screen.findByText('Missing permission')).toBeInTheDocument()
    expect(screen.getByLabelText('Name')).toHaveValue('Acme')
  })
})
