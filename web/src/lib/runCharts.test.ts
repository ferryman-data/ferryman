import { describe, expect, it } from 'vitest'
import type { Run } from '../api/client'
import {
  axisDuration,
  axisTime,
  compact,
  durationText,
  lacksChangeCounts,
  rowPoints,
  timingPoints,
} from './runCharts'
import { VIEWER_CLOCK } from './clock'

function run(over: Partial<Run>): Run {
  return {
    id: 'r',
    pipeline_id: 'p',
    pipeline_name: 'P',
    status: 'SUCCEEDED',
    attempt: 1,
    max_attempts: 4,
    retry: null,
    next_attempt_at: null,
    scheduled_for: null,
    worker_id: null,
    queued_at: '2026-10-01T10:00:00Z',
    started_at: '2026-10-01T10:00:10Z',
    staged_at: '2026-10-01T10:01:10Z',
    completed_at: '2026-10-01T10:01:40Z',
    records_extracted: 0,
    records_written: 0,
    records_skipped: 0,
    records_inserted: null,
    records_updated: null,
    records_deleted: null,
    error_message: null,
    checkpoint_data: null,
    ...over,
  }
}

describe('rowPoints', () => {
  it('puts the oldest run first, as a chart reads left to right in time', () => {
    // The API lists runs newest first.
    const points = rowPoints([run({ id: 'new' }), run({ id: 'old' })])
    expect(points.map((p) => p.id)).toEqual(['old', 'new'])
  })

  it('keeps an unrecorded change count unknown rather than zero', () => {
    const [p] = rowPoints([run({ records_extracted: 5 })])
    expect(p).toMatchObject({ read: 5, inserted: null, updated: null, deleted: null })
  })

  it('carries the recorded counts', () => {
    const [p] = rowPoints([run({ records_inserted: 3, records_updated: 2, records_deleted: 1 })])
    expect(p).toMatchObject({ inserted: 3, updated: 2, deleted: 1 })
  })
})

describe('timingPoints', () => {
  it('splits a run into time queued, extracting and merging', () => {
    const [p] = timingPoints([run({})])
    expect(p).toMatchObject({ queue: 10, extract: 60, merge: 30 })
  })

  it('ends the wait at the claim, not when the run had connected and prepared', () => {
    const [p] = timingPoints([run({ claimed_at: '2026-10-01T10:00:04Z' })])
    expect(p.queue).toBe(4)
  })

  it('gives a run Read and Staging or Extract, never both', () => {
    const [split, old] = timingPoints([run({}), run({ read_seconds: 40, stage_seconds: 15 })])
    expect(split).toMatchObject({ extract: null, read: 40, stage: 15 })
    expect(old).toMatchObject({ extract: 60, read: null, stage: null })
  })

  it('leaves a phase with a missing timestamp unknown', () => {
    const [p] = timingPoints([run({ staged_at: null })])
    expect(p).toMatchObject({ queue: 10, extract: null, merge: null })
  })
})

describe('lacksChangeCounts', () => {
  it('is true while any run in the window predates the change counts', () => {
    expect(lacksChangeCounts(rowPoints([run({ records_inserted: 1 }), run({})]))).toBe(true)
    expect(lacksChangeCounts(rowPoints([run({ records_inserted: 1 })]))).toBe(false)
  })
})

describe('durationText', () => {
  it('reads like the run table, and grows to hours', () => {
    expect(durationText(null)).toBe('—')
    expect(durationText(0.4)).toBe('<1s')
    expect(durationText(42)).toBe('42s')
    expect(durationText(125)).toBe('2m 5s')
    expect(durationText(3 * 3600 + 7 * 60)).toBe('3h 7m')
  })
})

describe('compact', () => {
  it('shortens large axis values', () => {
    expect(compact(950)).toBe('950')
    expect(compact(12_900)).toMatch(/^12\.9K$/)
  })
})

describe('axisTime', () => {
  it('labels runs within one day by their time, not the same date over and over', () => {
    const tick = axisTime([{ at: '2026-10-23T09:00:00Z' }, { at: '2026-10-23T15:30:00Z' }])
    expect(tick('2026-10-23T15:30:00Z')).toBe(
      new Date('2026-10-23T15:30:00Z').toLocaleTimeString('en-US', {
        hour: 'numeric',
        minute: '2-digit',
        ...VIEWER_CLOCK,
      }),
    )
  })

  it('labels runs minutes apart to the second, so no two read the same', () => {
    const tick = axisTime([{ at: '2026-10-23T09:00:05Z' }, { at: '2026-10-23T09:00:40Z' }])
    expect(tick('2026-10-23T09:00:05Z')).not.toBe(tick('2026-10-23T09:00:40Z'))
    expect(tick('2026-10-23T09:00:40Z')).toBe(
      new Date('2026-10-23T09:00:40Z').toLocaleTimeString('en-US', {
        hour: 'numeric',
        minute: '2-digit',
        second: '2-digit',
        ...VIEWER_CLOCK,
      }),
    )
  })

  it('labels nothing for an empty or unreadable time, rather than throwing', () => {
    const tick = axisTime([{ at: '2026-10-23T09:00:00Z' }])
    expect(tick('')).toBe('')
    expect(tick('not a time')).toBe('')
  })

  it('labels runs spread over days by their date', () => {
    const tick = axisTime([{ at: '2026-10-01T09:00:00Z' }, { at: '2026-10-23T09:00:00Z' }])
    expect(tick('2026-10-23T09:00:00Z')).toBe(
      new Date('2026-10-23T09:00:00Z').toLocaleDateString('en-US', { month: 'short', day: 'numeric' }),
    )
  })
})

describe('axisDuration', () => {
  it('starts the axis at a real zero', () => {
    expect(axisDuration(0)).toBe('0s')
    expect(axisDuration(90)).toBe('1m 30s')
  })

  it('gives every tick of a short axis its own label', () => {
    // Runs under a second put the ticks at quarters of one, which all read "<1s".
    expect([0, 0.25, 0.5, 0.75, 1].map(axisDuration)).toEqual(['0s', '250ms', '500ms', '750ms', '1s'])
    expect([0, 1.5, 3, 4.5, 6].map(axisDuration)).toEqual(['0s', '1.5s', '3s', '4.5s', '6s'])
    expect(axisDuration(12.5)).toBe('13s')
  })
})
