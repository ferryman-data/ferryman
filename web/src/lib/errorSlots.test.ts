import { act, renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { useErrorSlots } from './errorSlots'

describe('useErrorSlots', () => {
  it('has no error until a slot is set', () => {
    const { result } = renderHook(() => useErrorSlots())
    expect(result.current[0]).toBeNull()
  })

  it('a success in one slot does not clear another slot\'s failure', () => {
    const { result } = renderHook(() => useErrorSlots())
    act(() => result.current[1]('pipelines', 'Could not load pipelines'))
    act(() => result.current[1]('runs', null))
    expect(result.current[0]).toBe('Could not load pipelines')
  })

  it('exposes each slot, so a table can show only its own request\'s failure', () => {
    const { result } = renderHook(() => useErrorSlots())
    act(() => result.current[1]('runs', 'Could not load runs'))
    act(() => result.current[1]('connections', 'Could not load connections'))
    expect(result.current[2].runs).toBe('Could not load runs')
    expect(result.current[2].connections).toBe('Could not load connections')
  })

  it('clears once the failing slot itself succeeds', () => {
    const { result } = renderHook(() => useErrorSlots())
    act(() => result.current[1]('runs', 'Could not load runs'))
    act(() => result.current[1]('runs', null))
    expect(result.current[0]).toBeNull()
  })
})
