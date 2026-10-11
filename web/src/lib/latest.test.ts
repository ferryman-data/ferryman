import { renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { useLatestRequest } from './latest'

describe('useLatestRequest', () => {
  it('reports only the newest request as current', () => {
    const { result } = renderHook(() => useLatestRequest())
    const first = result.current()
    expect(first()).toBe(true)
    const second = result.current()
    expect(first()).toBe(false)
    expect(second()).toBe(true)
  })

  it('keeps a stable identity across renders', () => {
    const { result, rerender } = renderHook(() => useLatestRequest())
    const before = result.current
    rerender()
    expect(result.current).toBe(before)
  })
})
