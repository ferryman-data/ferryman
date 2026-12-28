import { describe, expect, it } from 'vitest'
import { canRestart, fromBeginningText, restartText, watermarkLabel } from './restart'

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
        cursor_text: '2026-10-19T08:00:00+00:00',
        completed_at: '2026-10-19T08:01:00Z',
        set_at: '2026-10-24T10:00:00Z',
      },
      'INCREMENTAL',
    )
    expect(text).toContain('reads past updated_at 2026-10-19T08:00:00+00:00')
    expect(text).toContain('(the run of ')
  })

  it('names a big number digit for digit, as the dialog does', () => {
    const text = restartText(
      {
        from: 'run',
        cursor_column: 'seq',
        // What a browser makes of 9007199254740993.
        cursor_value: 9007199254740992,
        cursor_text: '9007199254740993',
        set_at: '2026-10-24T10:00:00Z',
      },
      'INCREMENTAL',
    )
    expect(text).toContain('reads past seq 9007199254740993')

    const older = { from: 'run' as const, cursor_column: 'seq', cursor_value: 7, set_at: '' }
    expect(restartText(older, 'INCREMENTAL')).toContain('reads past seq 7')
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

describe('watermarkLabel', () => {
  it('shows a watermark as stored', () => {
    expect(watermarkLabel('2026-10-20T10:00:00+00:00')).toBe('2026-10-20T10:00:00+00:00')
    expect(watermarkLabel('9007199254740993')).toBe('9007199254740993')
    expect(watermarkLabel('a b')).toBe('a b')
  })

  it('quotes text the page cannot show as it is, every such character escaped', () => {
    expect(watermarkLabel('')).toBe('""')
    expect(watermarkLabel(' ')).toBe('"\\u0020"')
    expect(watermarkLabel('a  b')).toBe('"a\\u0020\\u0020b"')
    expect(watermarkLabel(' a')).toBe('"\\u0020a"')
    expect(watermarkLabel('a\tb')).toBe('"a\\tb"')
    expect(watermarkLabel('a\u00a0b')).toBe('"a\\u00a0b"')
  })

  it('never gives two watermarks one label', () => {
    const texts = ['', '""', 'a b', 'a  b', 'a\tb', 'a\u00a0b', '"a b"', 'a\\tb', '"a\\u0020b"']
    expect(new Set(texts.map(watermarkLabel)).size).toBe(texts.length)
  })
})
