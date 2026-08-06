import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import ConfirmDialog from './ConfirmDialog'

const noop = () => {}

describe('ConfirmDialog', () => {
  it('confirms on click', () => {
    const onConfirm = vi.fn()
    render(<ConfirmDialog title="Delete thing" onConfirm={onConfirm} onCancel={noop} />)
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    expect(onConfirm).toHaveBeenCalledTimes(1)
  })

  it('keeps confirm disabled until the typed value matches', () => {
    const onConfirm = vi.fn()
    render(
      <ConfirmDialog
        title="Delete thing"
        requireTyped="my-pipeline"
        onConfirm={onConfirm}
        onCancel={noop}
      />,
    )
    const confirm = screen.getByRole('button', { name: 'Delete' })
    expect(confirm).toBeDisabled()

    fireEvent.change(screen.getByLabelText(/type/i), { target: { value: 'wrong' } })
    expect(confirm).toBeDisabled()

    fireEvent.change(screen.getByLabelText(/type/i), { target: { value: 'my-pipeline' } })
    expect(confirm).toBeEnabled()
    fireEvent.click(confirm)
    expect(onConfirm).toHaveBeenCalledTimes(1)
  })

  it('cancels on Escape and on backdrop click', () => {
    const onCancel = vi.fn()
    const { rerender } = render(<ConfirmDialog title="T" onConfirm={noop} onCancel={onCancel} />)
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(onCancel).toHaveBeenCalledTimes(1)

    rerender(<ConfirmDialog title="T" onConfirm={noop} onCancel={onCancel} />)
    fireEvent.click(screen.getByTestId('modal-backdrop'))
    expect(onCancel).toHaveBeenCalledTimes(2)
  })

  it('renders a server error and extra children', () => {
    render(
      <ConfirmDialog title="T" error="boom" onConfirm={noop} onCancel={noop}>
        <span>extra control</span>
      </ConfirmDialog>,
    )
    expect(screen.getByText('boom')).toBeInTheDocument()
    expect(screen.getByText('extra control')).toBeInTheDocument()
  })

  it('disables confirm while busy', () => {
    render(<ConfirmDialog title="T" busy onConfirm={noop} onCancel={noop} />)
    expect(screen.getByRole('button', { name: 'Delete' })).toBeDisabled()
  })
})
