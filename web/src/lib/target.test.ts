import { describe, expect, it } from 'vitest'
import { placeText, routeEndText, writesToText } from './target'

describe('writesToText', () => {
  it('puts the namespace before the table', () => {
    expect(writesToText({ namespace: 'sales', table: 'orders' })).toBe('sales.orders')
  })

  it('joins a container and its folder with the separator the server gives', () => {
    expect(writesToText({ namespace: 'lake', table: 'sales/orders', separator: '/' })).toBe(
      'lake/sales/orders',
    )
    expect(placeText('lake', 'orders', '/')).toBe('lake/orders')
    expect(placeText('', 'orders', '/')).toBe('orders')
  })

  it('is just the table for a destination without a namespace', () => {
    expect(writesToText({ namespace: null, table: 'orders' })).toBe('orders')
  })

  it('has nothing to say when the server did not say', () => {
    expect(writesToText(undefined)).toBe('—')
    expect(writesToText(null)).toBe('—')
  })
})

describe('routeEndText', () => {
  it('joins a connection to where inside it with a middle dot', () => {
    expect(routeEndText({ connection: 'pg-src', place: 'sales.orders' })).toBe('pg-src · sales.orders')
  })

  it('is the bare connection when there is no place', () => {
    expect(routeEndText({ connection: 'warehouse' })).toBe('warehouse')
    expect(routeEndText({ connection: 'warehouse', place: null })).toBe('warehouse')
  })
})
