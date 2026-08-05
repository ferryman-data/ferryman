import { describe, expect, it } from 'vitest'
import {
  INTERVAL_PRESETS,
  MIN_INTERVAL_PRESETS,
  SLA_PRESETS,
  buildScheduleConfig,
  suggestName,
  toSeconds,
} from './schedule'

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

describe('buildScheduleConfig', () => {
  const values = { intervalSeconds: 900, slaSeconds: 14400, minIntervalSeconds: 300 }

  it('sends only the interval for FIXED_INTERVAL', () => {
    expect(buildScheduleConfig('FIXED_INTERVAL', values)).toEqual({ interval_seconds: 900 })
  })

  it('sends the SLA and its floor for SLA_DRIVEN', () => {
    // The scheduler reads sla_seconds and min_interval_seconds; omitting them silently
    // fell back to its 3600/60 defaults.
    expect(buildScheduleConfig('SLA_DRIVEN', values)).toEqual({
      sla_seconds: 14400,
      min_interval_seconds: 300,
    })
  })

  it('sends nothing for MANUAL', () => {
    expect(buildScheduleConfig('MANUAL', values)).toBeNull()
  })
})

describe('SLA presets', () => {
  it('offers staleness targets and a run floor', () => {
    expect(SLA_PRESETS.map((p) => p.seconds)).toEqual([3600, 14400, 43200, 86400])
    expect(MIN_INTERVAL_PRESETS.map((p) => p.seconds)).toEqual([60, 300, 900, 3600])
  })
})
