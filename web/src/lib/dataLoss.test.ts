import { describe, expect, it } from 'vitest'
import type { DataLoss } from '../api/client'
import { columnsText, dataLossShort, unaccepted } from './dataLoss'

const cut: DataLoss = {
  column: 'at',
  kind: 'FRACTION_CUT',
  from: 'timestamp(7) without time zone',
  to: 'timestamp without time zone',
  key: false,
}

describe('dataLossShort', () => {
  it('says how many digits a time keeps, 6 when its type names none', () => {
    expect(dataLossShort(cut)).toBe('seconds past 6 digits cut')
    expect(dataLossShort({ ...cut, to: 'datetime2(6)' })).toBe('seconds past 6 digits cut')
  })

  it('says the scale a numeric is rounded to', () => {
    expect(dataLossShort({ ...cut, kind: 'NUMERIC_ROUNDED', from: 'numeric', to: 'decimal(38,18)' })).toBe(
      'rounded past 18 places',
    )
    expect(dataLossShort({ ...cut, kind: 'NUMERIC_ROUNDED', to: 'number' })).toBe('rounded')
  })
})

describe('columnsText', () => {
  it('counts in words', () => {
    expect(columnsText(1)).toBe('1 column')
    expect(columnsText(2)).toBe('2 columns')
  })
})

describe('unaccepted', () => {
  it('leaves out a loss already accepted, and keeps one whose type or place in the key changed', () => {
    const inKey = { ...cut, key: true }
    const wider = { ...cut, to: 'datetime2(3)' }
    expect(unaccepted([cut, inKey, wider], [cut])).toEqual([inKey, wider])
    expect(unaccepted([cut], [])).toEqual([cut])
  })
})
