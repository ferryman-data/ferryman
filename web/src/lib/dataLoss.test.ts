import { describe, expect, it } from 'vitest'
import type { DataLoss } from '../api/client'
import { dataLossText } from './dataLoss'

const cut: DataLoss = {
  column: 'at',
  kind: 'FRACTION_CUT',
  from: 'timestamp(7) without time zone',
  to: 'timestamp without time zone',
  key: false,
}

describe('dataLossText', () => {
  it('names the types and what is lost', () => {
    expect(dataLossText(cut)).toBe(
      'timestamp(7) without time zone is written as timestamp without time zone: fractional seconds past what it keeps are cut.',
    )
    expect(dataLossText({ ...cut, kind: 'NUMERIC_ROUNDED', from: 'numeric', to: 'decimal(38,18)' })).toBe(
      'numeric is written as decimal(38,18): digits past its scale are rounded.',
    )
  })

  it('says a key column can make two source rows one', () => {
    expect(dataLossText({ ...cut, key: true })).toMatch(
      /It is in the key: two source rows that differ only in those fractional seconds become one row/,
    )
    expect(dataLossText({ ...cut, kind: 'NUMERIC_ROUNDED', key: true })).toMatch(
      /differ only past that scale/,
    )
  })
})
