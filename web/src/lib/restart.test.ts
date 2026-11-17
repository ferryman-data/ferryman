import { describe, expect, it } from 'vitest'
import { canRestart, fromBeginningText, restartPointLabel, restartText } from './restart'

describe('restartText', () => {
  it('says what a restart from the beginning reads, by strategy', () => {
    const start = { from: 'start' as const, set_at: '2026-10-24T10:00:00Z' }
    expect(restartText(start, 'INCREMENTAL')).toMatch(/reads the whole table/)
    expect(restartText(start, 'CDC')).toMatch(/snapshots the table again, then streams changes/)
    expect(restartText(start, 'CHANGE_TRACKING')).toMatch(/snapshots the table again/)
  })

  it('names the watermark and the run a rewind came from', () => {
    const text = restartText(
      {
        from: 'run',
        run_id: 'r1',
        cursor_column: 'updated_at',
        cursor_value: '2026-10-19T08:00:00+00:00',
        completed_at: '2026-10-19T08:01:00Z',
        set_at: '2026-10-24T10:00:00Z',
      },
      'INCREMENTAL',
    )
    expect(text).toContain('reads past updated_at 2026-10-19T08:00:00+00:00')
    expect(text).toContain('(the run of ')
  })
})

describe('canRestart', () => {
  it('is offered only where a run keeps a position', () => {
    expect(['FULL_LOAD', 'INCREMENTAL', 'CDC', 'CHANGE_TRACKING'].filter(canRestart)).toEqual([
      'INCREMENTAL',
      'CDC',
      'CHANGE_TRACKING',
    ])
  })
})

describe('fromBeginningText', () => {
  it('says a change read snapshots again, and deletes what the source lost under HARD_DELETE', () => {
    expect(fromBeginningText('INCREMENTAL', 'HARD_DELETE')).toBe('Reads the whole table again.')
    expect(fromBeginningText('CDC', 'IGNORE')).toBe(
      'Takes a new snapshot of the table, then streams changes.',
    )
    expect(fromBeginningText('CDC', 'HARD_DELETE')).toMatch(
      /new snapshot.*Rows the source no longer has are deleted from the destination\.$/,
    )
  })
})

describe('restartPointLabel', () => {
  const point = { run_id: 'r1', completed_at: '2026-10-20T10:01:00Z', cursor_value: 41 }

  it('says the watermark and nothing more when no later run left it unchanged', () => {
    expect(restartPointLabel({ ...point, later_runs: 0 })).toMatch(/ · 41$/)
  })

  it('counts the later runs that left the watermark where it was', () => {
    expect(restartPointLabel({ ...point, later_runs: 1 })).toMatch(/ · 41 · unchanged by 1 later run$/)
    expect(restartPointLabel({ ...point, later_runs: 12 })).toMatch(/ · 41 · unchanged by 12 later runs$/)
  })
})
