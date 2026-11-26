import { describe, expect, it } from 'vitest'
import {
  INTERVAL_PRESETS,
  MAX_TIMES,
  MIN_INTERVAL_PRESETS,
  SLA_PRESETS,
  browserTimeZone,
  buildScheduleConfig,
  defaultTimed,
  formatSeconds,
  nextRunText,
  retryProblem,
  retryText,
  retryWaits,
  rowCapText,
  scheduleText,
  scheduleTypeName,
  suggestName,
  timeZoneNames,
  timedFromConfig,
  timedProblem,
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
  const everyDay = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']
  const timed = { times: ['14:30', '02:00'], timeZone: 'America/Chicago', days: everyDay }
  const values = { intervalSeconds: 900, slaSeconds: 14400, minIntervalSeconds: 300, timed }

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

  it('sends the times in order and the zone for TIME_OF_DAY, and no days for every day', () => {
    expect(buildScheduleConfig('TIME_OF_DAY', values)).toEqual({
      times: ['02:00', '14:30'],
      time_zone: 'America/Chicago',
    })
  })

  it('sends the chosen days Monday first, whatever order they were ticked in', () => {
    const some = { ...values, timed: { ...timed, days: ['fri', 'mon'] } }
    expect(buildScheduleConfig('TIME_OF_DAY', some)).toMatchObject({ days: ['mon', 'fri'] })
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

// UX-11: the Pipelines list showed the enum (FIXED_INTERVAL), not the cadence.
describe('scheduleText', () => {
  it('reads each schedule type as its cadence', () => {
    expect(scheduleText('FIXED_INTERVAL', { interval_seconds: 900 })).toBe('every 15m')
    expect(scheduleText('SLA_DRIVEN', { sla_seconds: 3600, min_interval_seconds: 60 })).toBe('SLA 1h')
    expect(scheduleText('MANUAL', null)).toBe('Manual')
  })

  it("uses the scheduler's defaults for an omitted key", () => {
    expect(scheduleText('FIXED_INTERVAL', {})).toBe('every 1h')
    expect(scheduleText('SLA_DRIVEN', null)).toBe('SLA 1h')
  })
})

describe('formatSeconds', () => {
  it('uses the largest unit that divides evenly', () => {
    expect(formatSeconds(45)).toBe('45s')
    expect(formatSeconds(900)).toBe('15m')
    expect(formatSeconds(5400)).toBe('1h 30m')
    expect(formatSeconds(86400)).toBe('24h')
    expect(formatSeconds(172800)).toBe('2d')
  })
})

describe('nextRunText', () => {
  const now = new Date('2026-10-17T12:00:00Z')
  const at = (seconds: number) => new Date(now.getTime() + seconds * 1000).toISOString()

  it('counts down to a scheduled run', () => {
    expect(nextRunText({ at: at(12 * 60 + 30), attempt: 1, kind: 'scheduled' }, now)).toBe('in 12m')
    expect(nextRunText({ at: at(3 * 3600 + 5 * 60), attempt: 1, kind: 'scheduled' }, now)).toBe('in 3h 5m')
    expect(nextRunText({ at: at(2 * 86400 + 3600), attempt: 1, kind: 'scheduled' }, now)).toBe('in 2d')
  })

  it('does not show a count of zero minutes', () => {
    expect(nextRunText({ at: at(20), attempt: 1, kind: 'scheduled' }, now)).toBe('in under a minute')
  })

  it('says due now once the time has passed, since the scheduler queues it on its next tick', () => {
    expect(nextRunText({ at: at(-300), attempt: 1, kind: 'scheduled' }, now)).toBe('due now')
    expect(nextRunText({ at: at(0), attempt: 1, kind: 'scheduled' }, now)).toBe('due now')
  })

  it('names the next part of a capped backfill', () => {
    expect(nextRunText({ at: at(-5), attempt: 1, kind: 'continue' }, now)).toBe(
      'Next part of the backfill, due now',
    )
  })

  it('names a retry and its attempt', () => {
    expect(nextRunText({ at: at(120), attempt: 3, kind: 'retry' }, now)).toBe('Retry, attempt 3, in 2m')
    expect(nextRunText({ at: at(-5), attempt: 2, kind: 'retry' }, now)).toBe('Retry, attempt 2, due now')
  })
})

describe('rowCapText', () => {
  it('reads an unset cap as none and a cap as its count', () => {
    expect(rowCapText(null)).toBe('No cap')
    expect(rowCapText(undefined)).toBe('No cap')
    expect(rowCapText(1_000_000)).toBe((1_000_000).toLocaleString('en-US'))
  })
})

describe('retries', () => {
  it('converts a retry delay with a floor of a second, not a minute', () => {
    expect(toSeconds(0.5, 'minutes', 1)).toBe(30)
    expect(toSeconds(0.5, 'minutes')).toBe(60)
  })

  it('doubles the wait before each retry', () => {
    expect(retryWaits(4, 60)).toEqual([60, 120, 240, 480])
    expect(retryWaits(0, 60)).toEqual([])
  })

  it('says how often and after how long', () => {
    expect(retryText(3, 60)).toBe('3 times, after 1m, 2m and 4m')
    expect(retryText(1, 300)).toBe('1 time, after 5m')
    expect(retryText(0, 60)).toBe('Not retried')
  })

  it('refuses a last wait over 24 hours, as the server does', () => {
    expect(retryProblem(5, 3600)).toBeNull() // 16h last
    expect(retryProblem(10, 168)).toBeNull() // 23.9h last
    expect(retryProblem(10, 600)).toMatch(/^The last retry would wait 85h 20m; a wait can be at most 24h/)
    expect(retryProblem(0, 3600)).toBeNull()
  })
})

describe('a TIME_OF_DAY schedule', () => {
  const everyDay = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']

  it('is said by its times, in order, and its days', () => {
    expect(scheduleText('TIME_OF_DAY', { times: ['14:30', '02:00'], time_zone: 'UTC' })).toBe(
      'at 02:00 and 14:30',
    )
    expect(
      scheduleText('TIME_OF_DAY', {
        times: ['07:00'],
        time_zone: 'UTC',
        days: ['mon', 'tue', 'wed', 'thu', 'fri'],
      }),
    ).toBe('at 07:00 on weekdays')
    expect(scheduleText('TIME_OF_DAY', { times: ['07:00'], time_zone: 'UTC', days: ['sat', 'sun'] })).toBe(
      'at 07:00 on Sat and Sun',
    )
  })

  it('counts the times past the second in a list, and names them all with the zone when whole', () => {
    const config = { times: ['00:00', '06:00', '12:00', '18:00'], time_zone: 'America/Chicago' }
    expect(scheduleText('TIME_OF_DAY', config)).toBe('at 00:00, 06:00 and 2 more')
    expect(scheduleText('TIME_OF_DAY', config, true)).toBe(
      'at 00:00, 06:00, 12:00 and 18:00, America/Chicago time',
    )
  })

  it('is named in words', () => {
    expect(scheduleTypeName('TIME_OF_DAY')).toBe('At set times')
  })

  it('reads a stored schedule back for the form, every day when it names none', () => {
    expect(timedFromConfig({ times: ['02:00'], time_zone: 'Asia/Tokyo' })).toEqual({
      times: ['02:00'],
      timeZone: 'Asia/Tokyo',
      days: everyDay,
    })
    expect(timedFromConfig({ times: ['02:00'], time_zone: 'UTC', days: ['sun'] }).days).toEqual(['sun'])
  })

  it('starts at 02:00 every day in the zone of the browser', () => {
    expect(defaultTimed()).toEqual({ times: ['02:00'], timeZone: browserTimeZone(), days: everyDay })
  })

  it('says why it cannot be saved', () => {
    const ok = { times: ['02:00', '14:00'], timeZone: 'UTC', days: ['mon'] }
    expect(timedProblem(ok)).toBeNull()
    expect(timedProblem({ ...ok, times: ['02:00', ''] })).toMatch(/Enter each time/)
    expect(timedProblem({ ...ok, times: ['02:00', '02:00'] })).toMatch(/listed twice/)
    expect(timedProblem({ ...ok, days: [] })).toMatch(/at least one day/)
  })

  it('offers UTC first, then the zones the browser knows, and always the zone in use', () => {
    const names = timeZoneNames('Mars/Olympus')
    expect(names[0]).toBe('UTC')
    expect(names).toContain('America/Chicago')
    expect(names).toContain('Mars/Olympus')
    expect(new Set(names).size).toBe(names.length)
  })

  it('allows as many times as the API does', () => {
    expect(MAX_TIMES).toBe(24)
  })
})
