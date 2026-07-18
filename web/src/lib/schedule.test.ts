import { describe, expect, it } from 'vitest'
import { INTERVAL_PRESETS, suggestName, toSeconds } from './schedule'

describe('INTERVAL_PRESETS', () => {
  it('covers 15m to 24h in seconds', () => {
    expect(INTERVAL_PRESETS.map((p) => p.seconds)).toEqual([900, 1800, 3600, 21600, 86400])
    expect(INTERVAL_PRESETS[0].label).toBe('15m')
    expect(INTERVAL_PRESETS[4].label).toBe('24h')
  })
})

describe('toSeconds', () => {
  it('converts minutes and hours', () => {
    expect(toSeconds(15, 'minutes')).toBe(900)
    expect(toSeconds(2, 'hours')).toBe(7200)
  })
  it('floors at one minute', () => {
    expect(toSeconds(0, 'minutes')).toBe(60)
  })
})

describe('suggestName', () => {
  it('builds stream → destination', () => {
    expect(suggestName('demo_customers', 'warehouse')).toBe('demo_customers → warehouse')
  })
  it('returns empty when either side is missing', () => {
    expect(suggestName('', 'warehouse')).toBe('')
    expect(suggestName('t', '')).toBe('')
  })
})
