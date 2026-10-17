import { describe, expect, it } from 'vitest'
import { writesToText } from './target'

describe('writesToText', () => {
  it('puts the namespace before the table', () => {
    expect(writesToText({ namespace: 'sales', table: 'orders' })).toBe('sales.orders')
  })

  it('is just the table for a destination without a namespace', () => {
    expect(writesToText({ namespace: null, table: 'orders' })).toBe('orders')
  })

  it('has nothing to say when the server did not say', () => {
    expect(writesToText(undefined)).toBe('—')
    expect(writesToText(null)).toBe('—')
  })
})
