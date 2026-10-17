import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useNow } from './useNow'

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-10-17T12:00:00Z'))
})
afterEach(() => {
  vi.useRealTimers()
})

describe('useNow', () => {
  it('starts at the current time and moves on every interval', () => {
    const { result } = renderHook(() => useNow(1000))
    expect(result.current.toISOString()).toBe('2026-10-17T12:00:00.000Z')

    act(() => vi.advanceTimersByTime(3000))
    expect(result.current.toISOString()).toBe('2026-10-17T12:00:03.000Z')
  })

  it('stops ticking once unmounted', () => {
    const { unmount } = renderHook(() => useNow(1000))
    unmount()
    expect(vi.getTimerCount()).toBe(0)
  })
})
