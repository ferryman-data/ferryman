import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ToastProvider, useToast } from './ToastContext'

beforeEach(() => vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

function Trigger() {
  const toast = useToast()
  return (
    <>
      <button onClick={() => toast.success('Demo: run queued')}>ok</button>
      <button onClick={() => toast.error('Demo: A run is already in progress')}>bad</button>
    </>
  )
}

function renderWithProvider() {
  return render(
    <ToastProvider>
      <Trigger />
    </ToastProvider>,
  )
}

describe('ToastProvider', () => {
  it('shows a success toast and auto-dismisses it after 4s', () => {
    renderWithProvider()
    fireEvent.click(screen.getByText('ok'))
    expect(screen.getByText('Demo: run queued')).toBeTruthy()

    act(() => void vi.advanceTimersByTime(4000))
    expect(screen.queryByText('Demo: run queued')).toBeNull()
  })

  // Going on its timer, a toast whose Dismiss button had the focus took the focus with it (#388).
  it('holds a success toast while its Dismiss button has the focus, then gives it its time again', () => {
    renderWithProvider()
    fireEvent.click(screen.getByText('ok'))
    const dismiss = screen.getByRole('button', { name: 'Dismiss' })
    act(() => void vi.advanceTimersByTime(3000))
    act(() => dismiss.focus())
    act(() => void vi.advanceTimersByTime(10000))
    expect(screen.getByText('Demo: run queued')).toBeTruthy()
    expect(dismiss).toHaveFocus()

    act(() => dismiss.blur())
    act(() => void vi.advanceTimersByTime(3999))
    expect(screen.getByText('Demo: run queued')).toBeTruthy()
    act(() => void vi.advanceTimersByTime(1))
    expect(screen.queryByText('Demo: run queued')).toBeNull()
  })

  it('keeps an error toast past the auto-dismiss window', () => {
    renderWithProvider()
    fireEvent.click(screen.getByText('bad'))

    act(() => void vi.advanceTimersByTime(10000))
    expect(screen.getByText('Demo: A run is already in progress')).toBeTruthy()
  })

  it('dismisses one toast without removing the others', () => {
    renderWithProvider()
    fireEvent.click(screen.getByText('bad'))
    fireEvent.click(screen.getByText('ok'))
    expect(screen.getAllByRole('button', { name: /dismiss/i })).toHaveLength(2)

    // Target the success toast explicitly — DOM order is insertion order, which
    // `column-reverse` only flips visually.
    const success = screen.getByText('Demo: run queued').closest('.toast') as HTMLElement
    fireEvent.click(within(success).getByRole('button', { name: /dismiss/i }))

    expect(screen.getByText('Demo: A run is already in progress')).toBeTruthy()
    expect(screen.queryByText('Demo: run queued')).toBeNull()
  })

  it('throws when used outside a provider', () => {
    const quiet = vi.spyOn(console, 'error').mockImplementation(() => {})
    expect(() => render(<Trigger />)).toThrow()
    quiet.mockRestore()
  })
})
