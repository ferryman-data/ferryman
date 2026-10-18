import { describe, expect, it } from 'vitest'
import { byteLength } from './bytes'

describe('byteLength', () => {
  it('counts ASCII one byte a character', () => {
    expect(byteLength('orders')).toBe(6)
    expect(byteLength('')).toBe(0)
  })

  it('counts UTF-8 bytes, as a database does, not characters', () => {
    expect(byteLength('é')).toBe(2)
    expect(byteLength('日本')).toBe(6)
    expect(byteLength('😀')).toBe(4)
  })
})
