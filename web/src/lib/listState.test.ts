import { describe, expect, it } from 'vitest'
import { listStatus } from './listState'

describe('listStatus', () => {
  // L-23: "No pipelines yet" showed while the list was loading and beside a load error.
  it('is loading until the list arrives', () => {
    expect(listStatus(null, null)).toBe('loading')
  })

  it('shows neither loading nor empty when the load failed', () => {
    expect(listStatus(null, 'Could not load pipelines')).toBeNull()
  })

  it('is empty only for a list that loaded with no items', () => {
    expect(listStatus([], null)).toBe('empty')
    expect(listStatus([], 'a later refresh failed')).toBe('empty')
    expect(listStatus([1], null)).toBeNull()
  })
})
