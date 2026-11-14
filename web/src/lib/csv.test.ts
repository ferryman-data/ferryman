import { describe, expect, it } from 'vitest'
import { toCsv } from './csv'

describe('toCsv', () => {
  it('quotes every cell, doubles quotes and ends each row with CRLF', () => {
    expect(toCsv(['a', 'b'], [['x, y', 'say "hi"']])).toBe('"a","b"\r\n"x, y","say ""hi"""\r\n')
  })

  it('writes a number as it is and nothing for null', () => {
    expect(toCsv(['n', 'm'], [[12, null]])).toBe('"n","m"\r\n"12",""\r\n')
  })

  it.each(['=1+1', '+1', '-1', '@SUM(A1)', '\t=1', '\r=1'])(
    'keeps a spreadsheet from running %j as a formula',
    (value) => {
      expect(toCsv(['v'], [[value]])).toBe(`"v"\r\n"'${value}"\r\n`)
    },
  )

  it('leaves ordinary text alone, a minus inside it included', () => {
    expect(toCsv(['v'], [['orders-eu']])).toBe('"v"\r\n"orders-eu"\r\n')
  })
})
