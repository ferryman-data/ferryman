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

describe('ConfirmDialog focus across re-renders', () => {
  it('keeps focus inside the dialog when the parent re-renders', async () => {
    // M-24: the effect depended on onCancel, which callers pass inline, so every parent
    // render ran its cleanup and focused the button behind the modal.
    const { useState } = await import('react')
    function Parent() {
      const [n, setN] = useState(0)
      return (
        <>
          <button type="button">opener</button>
          <ConfirmDialog title="Drop" onConfirm={() => {}} onCancel={() => setN(n + 1)}>
            <input aria-label="confirm-name" onChange={() => setN(n + 1)} />
          </ConfirmDialog>
        </>
      )
    }
    render(<Parent />)
    const input = screen.getByLabelText('confirm-name')
    input.focus()
    fireEvent.change(input, { target: { value: 'x' } })
    expect(document.activeElement).toBe(input)
  })

  it('Escape calls the latest onCancel', () => {
    const first = vi.fn()
    const second = vi.fn()
    const { rerender } = render(<ConfirmDialog title="t" onConfirm={() => {}} onCancel={first} />)
    rerender(<ConfirmDialog title="t" onConfirm={() => {}} onCancel={second} />)
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(second).toHaveBeenCalledTimes(1)
    expect(first).not.toHaveBeenCalled()
  })
})
