import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { POLL_LOST_AFTER_MS, usePolling } from './usePolling'

function setVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { value: state, configurable: true })
  document.dispatchEvent(new Event('visibilitychange'))
}

beforeEach(() => {
  vi.useFakeTimers()
  Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true })
})
afterEach(() => {
  vi.useRealTimers()
})

describe('usePolling', () => {
  it('refreshes on the interval while enabled', () => {
    const refresh = vi.fn()
    renderHook(() => usePolling(refresh, true, 1000))
    expect(refresh).not.toHaveBeenCalled()
    act(() => vi.advanceTimersByTime(3000))
    expect(refresh).toHaveBeenCalledTimes(3)
  })

  it('does not poll while disabled, and stops when it becomes disabled', () => {
    const refresh = vi.fn()
    const { rerender } = renderHook(({ on }) => usePolling(refresh, on, 1000), {
      initialProps: { on: false },
    })
    act(() => vi.advanceTimersByTime(5000))
    expect(refresh).not.toHaveBeenCalled()

    rerender({ on: true })
    act(() => vi.advanceTimersByTime(2000))
    expect(refresh).toHaveBeenCalledTimes(2)

    rerender({ on: false })
    act(() => vi.advanceTimersByTime(5000))
    expect(refresh).toHaveBeenCalledTimes(2)
  })

  it('calls the latest callback, not the one from when polling started', () => {
    const first = vi.fn()
    const second = vi.fn()
    const { rerender } = renderHook(({ cb }) => usePolling(cb, true, 1000), {
      initialProps: { cb: first },
    })
    rerender({ cb: second })
    act(() => vi.advanceTimersByTime(1000))
    expect(first).not.toHaveBeenCalled()
    expect(second).toHaveBeenCalledTimes(1)
  })

  it('pauses while the tab is hidden and refreshes once as soon as it is visible again', () => {
    const refresh = vi.fn()
    renderHook(() => usePolling(refresh, true, 1000))
    act(() => setVisibility('hidden'))
    act(() => vi.advanceTimersByTime(5000))
    expect(refresh).not.toHaveBeenCalled()

    act(() => setVisibility('visible'))
    expect(refresh).toHaveBeenCalledTimes(1)
    act(() => vi.advanceTimersByTime(2000))
    expect(refresh).toHaveBeenCalledTimes(3)
  })

  it('waits for the answer to the last poll before asking again', async () => {
    let answer = () => {}
    const refresh = vi.fn(() => new Promise<void>((resolve) => (answer = resolve)))
    renderHook(() => usePolling(refresh, true, 1000))
    await act(() => vi.advanceTimersByTimeAsync(5000))
    expect(refresh).toHaveBeenCalledTimes(1)

    answer()
    await act(() => vi.advanceTimersByTimeAsync(1000))
    expect(refresh).toHaveBeenCalledTimes(2)
  })

  it('waits for an answer as long as nginx does', async () => {
    const refresh = vi.fn(() => new Promise<void>((resolve) => setTimeout(resolve, 299_000)))
    renderHook(() => usePolling(refresh, true, 1000))
    await act(() => vi.advanceTimersByTimeAsync(299_000))
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('asks again after a poll that failed, and after one whose answer never came', async () => {
    const refresh = vi.fn((): Promise<void> => new Promise(() => {}))
    refresh.mockImplementationOnce(() => Promise.reject(new Error('down')))
    renderHook(() => usePolling(refresh, true, 1000))
    await act(() => vi.advanceTimersByTimeAsync(2000))
    expect(refresh).toHaveBeenCalledTimes(2)

    await act(() => vi.advanceTimersByTimeAsync(POLL_LOST_AFTER_MS - 1000))
    expect(refresh).toHaveBeenCalledTimes(2)
    await act(() => vi.advanceTimersByTimeAsync(1000))
    expect(refresh).toHaveBeenCalledTimes(3)
  })

  it('stops polling on unmount', () => {
    const refresh = vi.fn()
    const { unmount } = renderHook(() => usePolling(refresh, true, 1000))
    unmount()
    act(() => vi.advanceTimersByTime(5000))
    act(() => setVisibility('visible'))
    expect(refresh).not.toHaveBeenCalled()
  })
})
