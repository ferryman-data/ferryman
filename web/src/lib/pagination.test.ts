import { describe, expect, it } from 'vitest'
import { pageCount, pageRange } from './pagination'

describe('pageCount', () => {
  it('rounds up a partial last page', () => {
    expect(pageCount(50, 25)).toBe(2)
    expect(pageCount(51, 25)).toBe(3)
  })
  it('is always at least one page, even when empty', () => {
    expect(pageCount(0, 25)).toBe(1)
  })
})

describe('pageRange', () => {
  it('describes the first page', () => {
    expect(pageRange(1, 25, 1455)).toEqual({ from: 1, to: 25 })
  })
  it('clamps the last page to the total', () => {
    expect(pageRange(59, 25, 1455)).toEqual({ from: 1451, to: 1455 })
  })
  it('reports zeroes for an empty set', () => {
    expect(pageRange(1, 25, 0)).toEqual({ from: 0, to: 0 })
  })
})
