import { describe, expect, it } from 'vitest'
import { justAfter } from './audit'

describe('justAfter', () => {
  it.each([
    ['2026-11-14T15:00:00.123456Z', '2026-11-14T15:00:00.123457Z'],
    ['2026-11-14T15:00:00.12Z', '2026-11-14T15:00:00.120001Z'],
    ['2026-11-14T15:00:00Z', '2026-11-14T15:00:00.000001Z'],
    ['2026-11-14T15:00:00.123456+02:00', '2026-11-14T15:00:00.123457+02:00'],
    // As SQLite gives it, with no zone: kept as it came.
    ['2026-11-14T15:00:00.123456', '2026-11-14T15:00:00.123457'],
  ])('%s is followed by %s', (at, after) => {
    expect(justAfter(at)).toBe(after)
  })

  it('carries the last microsecond of a second into the next one', () => {
    expect(justAfter('2026-11-14T15:00:59.999999Z')).toBe('2026-11-14T15:01:00.000Z')
  })

  it('leaves what is not a time alone', () => {
    expect(justAfter('yesterday')).toBe('yesterday')
  })
})
