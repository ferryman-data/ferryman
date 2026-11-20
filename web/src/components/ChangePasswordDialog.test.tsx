import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import * as auth from '../auth/AuthContext'
import ChangePasswordDialog from './ChangePasswordDialog'

const show = (onClose = vi.fn(), passwordChanged = vi.fn()) => {
  vi.spyOn(auth, 'useAuth').mockReturnValue({ passwordChanged } as never)
  render(<ChangePasswordDialog onClose={onClose} />)
  return { onClose, passwordChanged }
}

const fill = (current: string, password: string, confirm: string) => {
  fireEvent.change(screen.getByLabelText('Current password *'), { target: { value: current } })
  fireEvent.change(screen.getByLabelText('New password *'), { target: { value: password } })
  fireEvent.change(screen.getByLabelText('Confirm new password *'), { target: { value: confirm } })
}

const submit = () => screen.getByRole('button', { name: 'Change password' })

describe('ChangePasswordDialog', () => {
  afterEach(() => vi.restoreAllMocks())

  it('needs the current password and a matching new one', () => {
    show()
    expect(submit()).toBeDisabled()
    fill('', 'a-new-password', 'a-new-password')
    expect(submit()).toBeDisabled()
    fill('old-password', 'a-new-password', 'another-one')
    expect(submit()).toBeDisabled()
    expect(screen.getByText("The passwords don't match.")).toBeInTheDocument()
    fill('old-password', 'a-new-password', 'a-new-password')
    expect(submit()).toBeEnabled()
  })

  it('sends both passwords, then signs out everywhere, here included', async () => {
    const change = vi.spyOn(api, 'changeOwnPassword').mockResolvedValue(undefined)
    const { passwordChanged } = show()
    expect(screen.getByText(/signed out everywhere, here included/)).toBeInTheDocument()
    fill('old-password', 'a-new-password', 'a-new-password')
    fireEvent.click(submit())
    await waitFor(() => expect(passwordChanged).toHaveBeenCalled())
    expect(change).toHaveBeenCalledWith('old-password', 'a-new-password')
  })

  it('keeps a refusal and what was typed in the dialog', async () => {
    vi.spyOn(api, 'changeOwnPassword').mockRejectedValue(new Error('Your current password is incorrect'))
    const { onClose, passwordChanged } = show()
    fill('wrong', 'a-new-password', 'a-new-password')
    fireEvent.click(submit())
    expect(await screen.findByRole('alert')).toHaveTextContent('Your current password is incorrect')
    expect(screen.getByLabelText('Current password *')).toHaveValue('wrong')
    expect(onClose).not.toHaveBeenCalled()
    expect(passwordChanged).not.toHaveBeenCalled()
  })
})
