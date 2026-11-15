import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import Toaster, { type Toast } from './Toaster'

const toast = (over: Partial<Toast> = {}): Toast => ({
  id: 1,
  kind: 'success',
  message: 'saved',
  ...over,
})

describe('Toaster', () => {
  it('renders nothing at all when there are no toasts', () => {
    const { container } = render(<Toaster toasts={[]} onDismiss={() => {}} />)
    expect(container.firstChild).toBeNull()
  })

  it('uses role=status for success and role=alert for errors', () => {
    render(
      <Toaster toasts={[toast(), toast({ id: 2, kind: 'error', message: 'boom' })]} onDismiss={() => {}} />,
    )
    // Errors are assertive so a screen reader interrupts; successes are polite.
    expect(screen.getByRole('status')).toHaveTextContent('saved')
    expect(screen.getByRole('alert')).toHaveTextContent('boom')
  })

  it('dismisses the toast that was clicked', () => {
    const onDismiss = vi.fn()
    render(<Toaster toasts={[toast(), toast({ id: 2, message: 'second' })]} onDismiss={onDismiss} />)
    // Newest first: the one in front is the second raised.
    fireEvent.click(screen.getAllByLabelText('Dismiss')[0])
    expect(onDismiss).toHaveBeenCalledWith(2)
  })

  it('shows one toast alone, with nothing to open', () => {
    render(<Toaster toasts={[toast()]} onDismiss={() => {}} />)
    expect(screen.queryByRole('button', { name: /notifications/ })).toBeNull()
    expect(screen.getByRole('status')).not.toHaveAttribute('data-depth')
  })

  it('stacks several: the newest in front, the ones before it behind with their buttons out of reach', () => {
    const toasts = [1, 2, 3, 4, 5].map((id) => toast({ id, message: `saved ${id}` }))
    render(<Toaster toasts={toasts} onDismiss={() => {}} />)
    const all = [...document.querySelectorAll<HTMLElement>('.toast')]
    // Newest first in the page, as on screen; it is whole and its button takes the keyboard.
    expect(all.map((t) => t.textContent)).toEqual(['saved 5', 'saved 4', 'saved 3', 'saved 2', 'saved 1'])
    expect(all[0]).not.toHaveAttribute('data-depth')
    expect(all[0].querySelector('button')).not.toHaveAttribute('inert')
    // Two show an edge behind it; the rest are there and out of sight.
    expect(all.slice(1).map((t) => t.dataset.depth)).toEqual(['1', '2', '3', '3'])
    for (const behind of all.slice(1)) expect(behind.querySelector('button')).toHaveAttribute('inert')
    expect(document.querySelector('.toasts')).toHaveClass('stacked')
  })

  it('keeps a toast behind the newest announced: two raised together both keep their role and text', () => {
    // A save that also warns raises a success and an error in one go; the first is behind the
    // second from its first render, and must still be said.
    render(
      <Toaster toasts={[toast(), toast({ id: 2, kind: 'error', message: 'boom' })]} onDismiss={() => {}} />,
    )
    expect(screen.getByRole('status')).toHaveTextContent('saved')
    expect(screen.getByRole('status')).not.toHaveAttribute('inert')
    expect(screen.getByRole('alert')).toHaveTextContent('boom')
  })

  it('opens the stack into the column from its button, and closes it again', () => {
    const toasts = [1, 2, 3].map((id) => toast({ id, message: `saved ${id}` }))
    render(<Toaster toasts={toasts} onDismiss={() => {}} />)
    const open = screen.getByRole('button', { name: 'Show all 3 notifications' })
    expect(open).toHaveAttribute('aria-expanded', 'false')

    fireEvent.click(open)
    expect(document.querySelector('.toasts')).not.toHaveClass('stacked')
    for (const t of document.querySelectorAll('.toast')) {
      expect(t.querySelector('button')).not.toHaveAttribute('inert')
      expect(t).not.toHaveAttribute('data-depth')
    }
    const close = screen.getByRole('button', { name: 'Stack notifications' })
    expect(close).toHaveAttribute('aria-expanded', 'true')

    fireEvent.click(close)
    expect(document.querySelector('.toasts')).toHaveClass('stacked')
  })

  it('starts the next stack closed once an opened one is down to a single toast', () => {
    const two = [toast(), toast({ id: 2, message: 'second' })]
    const { rerender } = render(<Toaster toasts={two} onDismiss={() => {}} />)
    fireEvent.click(screen.getByRole('button', { name: 'Show all 2 notifications' }))
    rerender(<Toaster toasts={[two[1]]} onDismiss={() => {}} />)
    rerender(<Toaster toasts={[two[1], toast({ id: 3, message: 'third' })]} onDismiss={() => {}} />)
    expect(document.querySelector('.toasts')).toHaveClass('stacked')
  })

  it('keeps the stack open over a focused Dismiss button when a newer toast arrives', () => {
    // An action finishing while the keyboard is on Dismiss must not put that button behind
    // the new toast, out of sight and out of reach.
    const first = toast()
    const { rerender } = render(<Toaster toasts={[first]} onDismiss={() => {}} />)
    const dismiss = screen.getByLabelText('Dismiss')
    fireEvent.focus(dismiss)

    rerender(<Toaster toasts={[first, toast({ id: 2, message: 'second' })]} onDismiss={() => {}} />)
    expect(document.querySelector('.toasts')).not.toHaveClass('stacked')
    expect(dismiss).not.toHaveAttribute('inert')
    expect(screen.getByRole('button', { name: 'Stack notifications' })).toBeInTheDocument()

    // Once the focus has left, it is a stack again.
    fireEvent.blur(dismiss)
    expect(document.querySelector('.toasts')).toHaveClass('stacked')
  })

  it('closes from its button after opening over a focused Dismiss button', () => {
    // Pressing the button moves the focus to it first. That must not close the stack before
    // the press lands, or the press would open it again.
    const first = toast()
    const { rerender } = render(<Toaster toasts={[first]} onDismiss={() => {}} />)
    const dismiss = screen.getByLabelText('Dismiss')
    fireEvent.focus(dismiss)
    rerender(<Toaster toasts={[first, toast({ id: 2, message: 'second' })]} onDismiss={() => {}} />)

    const close = screen.getByRole('button', { name: 'Stack notifications' })
    fireEvent.blur(dismiss, { relatedTarget: close })
    expect(document.querySelector('.toasts')).not.toHaveClass('stacked')
    expect(close).toHaveAttribute('aria-expanded', 'true')

    fireEvent.click(close)
    expect(document.querySelector('.toasts')).toHaveClass('stacked')
  })

  it('stays stacked when the newest toast holds the focus', () => {
    const toasts = [toast(), toast({ id: 2, message: 'second' })]
    render(<Toaster toasts={toasts} onDismiss={() => {}} />)
    fireEvent.focus(screen.getAllByLabelText('Dismiss')[0])
    expect(document.querySelector('.toasts')).toHaveClass('stacked')
  })
})
