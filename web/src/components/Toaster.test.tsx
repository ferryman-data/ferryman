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
      <Toaster
        toasts={[toast(), toast({ id: 2, kind: 'error', message: 'boom' })]}
        onDismiss={() => {}}
      />,
    )
    // Errors are assertive so a screen reader interrupts; successes are polite.
    expect(screen.getByRole('status')).toHaveTextContent('saved')
    expect(screen.getByRole('alert')).toHaveTextContent('boom')
  })

  it('dismisses the toast that was clicked', () => {
    const onDismiss = vi.fn()
    render(
      <Toaster toasts={[toast(), toast({ id: 2, message: 'second' })]} onDismiss={onDismiss} />,
    )
    fireEvent.click(screen.getAllByLabelText('Dismiss')[1])
    expect(onDismiss).toHaveBeenCalledWith(2)
  })
})
