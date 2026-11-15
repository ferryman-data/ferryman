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
    fireEvent.click(screen.getAllByLabelText('Dismiss')[1])
    expect(onDismiss).toHaveBeenCalledWith(2)
  })

  it('shows one toast alone, with nothing to open', () => {
    render(<Toaster toasts={[toast()]} onDismiss={() => {}} />)
    expect(screen.queryByRole('button', { name: /notifications/ })).toBeNull()
    expect(screen.getByRole('status')).not.toHaveAttribute('data-depth')
  })

  it('stacks several: the newest in front, the ones before it behind and out of reach', () => {
    const toasts = [1, 2, 3, 4, 5].map((id) => toast({ id, message: `saved ${id}` }))
    render(<Toaster toasts={toasts} onDismiss={() => {}} />)
    const all = [...document.querySelectorAll<HTMLElement>('.toast')]
    // Oldest first in the list; the newest is whole and takes the keyboard.
    expect(all[4]).not.toHaveAttribute('data-depth')
    expect(all[4]).not.toHaveAttribute('inert')
    // Two show an edge behind it; the rest are there and out of sight.
    expect(all.slice(0, 4).map((t) => t.dataset.depth)).toEqual(['3', '3', '2', '1'])
    for (const behind of all.slice(0, 4)) expect(behind).toHaveAttribute('inert')
    expect(document.querySelector('.toasts')).toHaveClass('stacked')
  })

  it('opens the stack into the column from its button, and closes it again', () => {
    const toasts = [1, 2, 3].map((id) => toast({ id, message: `saved ${id}` }))
    render(<Toaster toasts={toasts} onDismiss={() => {}} />)
    const open = screen.getByRole('button', { name: 'Show all 3 notifications' })
    expect(open).toHaveAttribute('aria-expanded', 'false')

    fireEvent.click(open)
    expect(document.querySelector('.toasts')).not.toHaveClass('stacked')
    for (const t of document.querySelectorAll('.toast')) {
      expect(t).not.toHaveAttribute('inert')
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
})
