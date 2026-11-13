import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import ConfirmDialog from './ConfirmDialog'

const noop = () => {}

describe('ConfirmDialog', () => {
  it('as info, shows one Close, and Escape closes it too', () => {
    const onCancel = vi.fn()
    render(<ConfirmDialog title="ci-deploy" info onCancel={onCancel} />)
    expect(screen.getAllByRole('button').map((b) => b.textContent)).toEqual(['Close'])
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(onCancel).toHaveBeenCalledTimes(2)
  })

  it('confirms on click', () => {
    const onConfirm = vi.fn()
    render(<ConfirmDialog title="Delete thing" onConfirm={onConfirm} onCancel={noop} />)
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    expect(onConfirm).toHaveBeenCalledTimes(1)
  })

  it('as a form, confirms on Enter in a field, but only once it may', () => {
    const onConfirm = vi.fn()
    const { rerender } = render(
      <ConfirmDialog title="New thing" asForm canConfirm={false} onConfirm={onConfirm} onCancel={noop}>
        <input aria-label="Name" />
      </ConfirmDialog>,
    )
    const confirm = screen.getByRole('button', { name: 'Delete' })
    expect(confirm).toHaveAttribute('type', 'submit')
    fireEvent.submit(screen.getByLabelText('Name').closest('form')!)
    expect(onConfirm).not.toHaveBeenCalled()
    rerender(
      <ConfirmDialog title="New thing" asForm onConfirm={onConfirm} onCancel={noop}>
        <input aria-label="Name" />
      </ConfirmDialog>,
    )
    fireEvent.submit(screen.getByLabelText('Name').closest('form')!)
    expect(onConfirm).toHaveBeenCalledTimes(1)
  })

  it('keeps confirm disabled until the typed value matches', () => {
    const onConfirm = vi.fn()
    render(
      <ConfirmDialog title="Delete thing" requireTyped="my-pipeline" onConfirm={onConfirm} onCancel={noop} />,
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

  it('renders at the body, outside the container that opened it', () => {
    // Inside .page-head the dialog's own buttons took the page head's button style.
    const { container } = render(
      <div className="page-head">
        <ConfirmDialog title="Delete thing" onConfirm={noop} onCancel={noop} />
      </div>,
    )
    const backdrop = screen.getByTestId('modal-backdrop')
    expect(container.contains(backdrop)).toBe(false)
    expect(backdrop.parentElement).toBe(document.body)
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

  it('brings a refusal into view when it arrives', () => {
    // Review of #357: in a dialog taller than the window the actions stay pinned while the
    // content scrolls, so a refusal at the end of the content could be off screen.
    const scrollIntoView = vi.fn()
    HTMLElement.prototype.scrollIntoView = scrollIntoView
    try {
      const { rerender } = render(<ConfirmDialog title="T" onConfirm={noop} onCancel={noop} />)
      expect(scrollIntoView).not.toHaveBeenCalled()
      rerender(
        <ConfirmDialog title="T" error="A user with this email exists" onConfirm={noop} onCancel={noop} />,
      )
      expect(scrollIntoView).toHaveBeenCalledWith({ block: 'nearest' })
      expect(scrollIntoView.mock.contexts[0]).toBe(screen.getByRole('alert'))
    } finally {
      delete (HTMLElement.prototype as { scrollIntoView?: unknown }).scrollIntoView
    }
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

describe('ConfirmDialog while busy and under pointer and keyboard edge cases', () => {
  it('cannot be dismissed while a request is in flight', () => {
    // Escape, the backdrop and Cancel all closed it mid-request, so a failed delete or cancel
    // set its error on a dialog that was gone and the user never saw it.
    const onCancel = vi.fn()
    render(<ConfirmDialog title="Delete thing" busy onConfirm={noop} onCancel={onCancel} />)
    fireEvent.keyDown(document, { key: 'Escape' })
    fireEvent.click(screen.getByTestId('modal-backdrop'))
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled()
    expect(onCancel).not.toHaveBeenCalled()
  })

  it('offers only its confirm button when it is not dismissible', () => {
    const onCancel = vi.fn()
    const onConfirm = vi.fn()
    render(
      <ConfirmDialog
        title="New key"
        confirmLabel="Done"
        dismissible={false}
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    )
    fireEvent.keyDown(document, { key: 'Escape' })
    fireEvent.click(screen.getByTestId('modal-backdrop'))
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull()
    expect(onCancel).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(onConfirm).toHaveBeenCalledTimes(1)
  })

  it('stays open when a drag that began inside the dialog ends on the backdrop', () => {
    // Selecting text in the "type the name" input and releasing outside the modal produced a
    // click on the backdrop, which closed the dialog and discarded what was typed.
    const onCancel = vi.fn()
    render(<ConfirmDialog title="Delete thing" requireTyped="x" onConfirm={noop} onCancel={onCancel} />)
    fireEvent.mouseDown(screen.getByRole('dialog'))
    fireEvent.click(screen.getByTestId('modal-backdrop'))
    expect(onCancel).not.toHaveBeenCalled()

    fireEvent.mouseDown(screen.getByTestId('modal-backdrop'))
    fireEvent.click(screen.getByTestId('modal-backdrop'))
    expect(onCancel).toHaveBeenCalledTimes(1)
  })

  it('keeps Shift+Tab inside the dialog from the moment it opens', () => {
    // Focus starts on the dialog container, which is neither the first nor the last control,
    // so the wrap never happened and focus left the modal for the page behind it.
    render(<ConfirmDialog title="Delete thing" onConfirm={noop} onCancel={noop} />)
    expect(document.activeElement).toBe(screen.getByRole('dialog'))
    fireEvent.keyDown(document, { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Delete' }))
  })

  it('does not count disabled controls as the first or last stop', () => {
    render(
      <ConfirmDialog title="Delete thing" onConfirm={noop} onCancel={noop}>
        <input aria-label="locked" disabled />
        <select aria-label="pick">
          <option>a</option>
        </select>
      </ConfirmDialog>,
    )
    const confirm = screen.getByRole('button', { name: 'Delete' })
    confirm.focus()
    fireEvent.keyDown(document, { key: 'Tab' })
    // Wraps to the first enabled stop: the select, not the disabled input.
    expect(document.activeElement).toBe(screen.getByLabelText('pick'))
  })
})
