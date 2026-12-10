import { describe, expect, it } from 'vitest'
import { aDay, dayStart } from './days'

describe('dayStart', () => {
  it('is the instant a day starts in the viewer zone, and the day after for the end of a range', () => {
    expect(dayStart('2026-12-10')).toBe(new Date(2026, 11, 10).toISOString())
    expect(dayStart('2026-12-31', 1)).toBe(new Date(2027, 0, 1).toISOString())
  })
  it('is nothing for text that is no day', () => {
    for (const text of [
      '',
      'today',
      '2026-12',
      '12/10/2026',
      '2026-12-10T00:00',
      '2026-02-31',
      '2026-13-01',
      '2026-00-10',
    ])
      expect(dayStart(text)).toBeUndefined()
  })
})

describe('aDay', () => {
  it('keeps a day and drops anything else an address holds', () => {
    expect(aDay('2026-12-10')).toBe('2026-12-10')
    expect(aDay('yesterday')).toBe('')
    expect(aDay('2026-02-31')).toBe('')
    expect(aDay('')).toBe('')
  })
})
