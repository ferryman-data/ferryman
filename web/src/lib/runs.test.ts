import { describe, expect, it } from 'vitest'
import type { Run } from '../api/client'
import {
  errorHeadline,
  MAX_RUN_FLOOR,
  filterStatuses,
  runFloor,
  formatBetween,
  formatDuration,
  isRetryable,
  pipelineStatusClass,
  relativeTime,
  retryLine,
  shortWhen,
  shownStatus,
  shownStatusClass,
  statusClass,
  statusLabel,
  waitingLine,
} from './runs'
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
    queued_at: null,
    started_at: null,
    staged_at: null,
    completed_at: null,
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

describe('statusClass', () => {
  it('maps statuses to triage colors', () => {
    expect(statusClass('SUCCEEDED')).toBe('pill ok')
    expect(statusClass('FAILED')).toBe('pill fail')
    expect(statusClass('CONFIG_ERROR')).toBe('pill config')
    expect(statusClass('RUNNING')).toBe('pill running')
  })
})

describe('statusLabel', () => {
  it('sentence-cases enum values', () => {
    expect(statusLabel('SUCCEEDED')).toBe('Succeeded')
    expect(statusLabel('CONFIG_ERROR')).toBe('Config error')
    expect(statusLabel('QUEUED')).toBe('Queued')
    expect(statusLabel('ACTIVE')).toBe('Active')
  })
})

describe('runFloor', () => {
  it('is a whole number the API takes, else none', () => {
    expect(runFloor('0')).toBe(0)
    expect(runFloor('1000')).toBe(1000)
    expect(runFloor(String(MAX_RUN_FLOOR))).toBe(MAX_RUN_FLOOR)
    for (const text of ['', '-1', '1.5', '1e3', ' 5', 'many', String(MAX_RUN_FLOOR + 1)])
      expect(runFloor(text)).toBeUndefined()
  })
})

describe('filterStatuses', () => {
  it('asks for every stage of a run under way as Running, and both kinds of failure as Failed', () => {
    expect(filterStatuses('running')).toEqual(['QUEUED', 'CLAIMED', 'RUNNING', 'STAGED', 'MERGING'])
    expect(filterStatuses('failed')).toEqual(['FAILED', 'CONFIG_ERROR'])
  })
  it('asks for nothing with no filter, or one it does not know', () => {
    expect(filterStatuses('')).toBeUndefined()
    expect(filterStatuses('FAILED')).toBeUndefined()
  })
})

describe('isRetryable', () => {
  it('only FAILED is retryable; CONFIG_ERROR is terminal', () => {
    expect(isRetryable('FAILED')).toBe(true)
    expect(isRetryable('CONFIG_ERROR')).toBe(false)
  })
})

describe('formatBetween', () => {
  it('formats seconds and minutes', () => {
    expect(formatBetween('2026-01-01T00:00:00Z', '2026-01-01T00:00:04Z')).toBe('4s')
    expect(formatBetween('2026-01-01T00:00:00Z', '2026-01-01T00:01:05Z')).toBe('1m 5s')
    expect(formatBetween('2026-01-01T00:00:00Z', '2026-01-01T00:59:59Z')).toBe('59m 59s')
    // #282: there was no hours unit, so this read "183m 12s".
    expect(formatBetween('2026-01-01T00:00:00Z', '2026-01-01T03:03:12Z')).toBe('3h 3m')
  })
  it('says a sub-second span is under a second, not 0s', () => {
    // UX-24: fast runs read "0s".
    expect(formatBetween('2026-01-01T00:00:00Z', '2026-01-01T00:00:00.400Z')).toBe('<1s')
    expect(formatBetween('2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')).toBe('<1s')
  })
  it('dashes on missing or negative', () => {
    expect(formatBetween(null, '2026-01-01T00:00:00Z')).toBe('—')
    expect(formatBetween('2026-01-01T00:00:00Z', null)).toBe('—')
    expect(formatBetween('2026-01-01T00:01:00Z', '2026-01-01T00:00:00Z')).toBe('—')
  })
})

describe('formatDuration', () => {
  it('returns dash without a start time', () => {
    expect(formatDuration(run({}))).toBe('—')
  })
  it('computes seconds and minutes', () => {
    expect(
      formatDuration(run({ started_at: '2026-01-01T00:00:00Z', completed_at: '2026-01-01T00:00:04Z' })),
    ).toBe('4s')
    expect(
      formatDuration(run({ started_at: '2026-01-01T00:00:00Z', completed_at: '2026-01-01T00:01:05Z' })),
    ).toBe('1m 5s')
  })
})

describe('pipelineStatusClass', () => {
  it('colors paused with warn rather than the muted canceled style', () => {
    expect(pipelineStatusClass('PAUSED')).toBe('pill paused')
    expect(pipelineStatusClass('ACTIVE')).toBe('pill ok')
    expect(pipelineStatusClass('ARCHIVED')).toBe('pill canceled')
    expect(pipelineStatusClass('CONFIG_ERROR')).toBe('pill fail')
  })
})

describe('pipelineStatusClass — disabled', () => {
  it('gives disabled its own class, distinct from paused and canceled', () => {
    expect(pipelineStatusClass('DISABLED')).toBe('pill disabled')
    expect(pipelineStatusClass('PAUSED')).toBe('pill paused')
    expect(pipelineStatusClass('ARCHIVED')).toBe('pill canceled')
  })
})

// UX-08: the run detail showed a whole traceback, with the one line that says what went wrong
// at the bottom, and "retry 3" with no word on whether another attempt was coming.
const TRACE = `Traceback (most recent call last):
  File "/app/src/ferryman/worker/executor.py", line 210, in execute
    source.connect(config)
  File "/app/src/ferryman/connectors/sources/postgres.py", line 88, in connect
    raise PipelineConfigError(msg)
ferryman.errors.PipelineConfigError: logical decoding requires wal_level >= logical
`

describe('errorHeadline', () => {
  it('takes the exception line from a traceback, without the module path', () => {
    expect(errorHeadline(TRACE)).toBe('logical decoding requires wal_level >= logical')
  })

  it('keeps the exception name when it is not a config error', () => {
    const t = TRACE.replace(
      'ferryman.errors.PipelineConfigError: logical decoding requires wal_level >= logical',
      'psycopg2.OperationalError: connection to server at "db" failed: Connection refused\n\tIs the server running?',
    )
    expect(errorHeadline(t)).toBe('OperationalError: connection to server at "db" failed: Connection refused')
  })

  it('uses the last exception of a chained traceback', () => {
    const chained = `${TRACE}\nDuring handling of the above exception, another exception occurred:\n\n${TRACE.replace(
      'ferryman.errors.PipelineConfigError: logical decoding requires wal_level >= logical',
      'RuntimeError: could not acquire the staging lock',
    )}`
    expect(errorHeadline(chained)).toBe('RuntimeError: could not acquire the staging lock')
  })

  it('returns a plain message unchanged', () => {
    expect(errorHeadline('Canceled by admin@ferryman.dev')).toBe('Canceled by admin@ferryman.dev')
  })
})

describe('retryLine', () => {
  it('says a config error is terminal', () => {
    expect(retryLine(run({ status: 'CONFIG_ERROR' }))).toMatch(/won't be retried/)
  })

  it('counts attempts and reports exhaustion', () => {
    expect(retryLine(run({ status: 'FAILED', attempt: 4, retry: 'exhausted' }))).toBe(
      'Attempt 4 of 4 · retries exhausted',
    )
  })

  it("gives no total for a run past the pipeline's current limit", () => {
    expect(retryLine(run({ status: 'FAILED', attempt: 4, max_attempts: null, retry: 'exhausted' }))).toBe(
      'Attempt 4 · retries exhausted',
    )
  })

  it('gives the day and time of a queued retry', () => {
    // #282: a time of day alone misread on a run from another day.
    const at = '2026-10-12T21:46:00Z'
    const line = retryLine(run({ status: 'FAILED', retry: 'retried', next_attempt_at: at }))
    expect(line).toBe(`Attempt 1 of 4 · next attempt ${shortWhen(at)}`)
    // The day too, in whatever zone and language the tests run in.
    expect(line).toContain(new Date(at).toLocaleDateString('en-US', { month: 'short', day: 'numeric' }))
  })

  it('names the attempt that already retried it', () => {
    expect(retryLine(run({ status: 'FAILED', attempt: 2, retry: 'retried' }))).toBe(
      'Attempt 2 of 4 · retried as attempt 3',
    )
  })

  it('explains each reason a failure is not retried', () => {
    expect(retryLine(run({ status: 'FAILED', retry: 'pending' }))).toMatch(/will be retried shortly/)
    expect(retryLine(run({ status: 'FAILED', retry: 'superseded' }))).toMatch(/a later run replaced it/)
    expect(retryLine(run({ status: 'FAILED', retry: 'inactive' }))).toMatch(/paused or disabled/)
    expect(retryLine(run({ status: 'FAILED', attempt: 1, max_attempts: 4, retry: 'held' }))).toBe(
      'Attempt 1 of 4 · retried once its connection is active again',
    )
  })

  it('says nothing for other statuses', () => {
    expect(retryLine(run({ status: 'SUCCEEDED' }))).toBeNull()
  })
})

describe('shortWhen', () => {
  // UX-09: the table showed "10/11/2026, 9:40:39 PM"; the approved design is "Oct 11, 9:40 PM".
  it('formats month, day and minute, without seconds or year', () => {
    const iso = '2026-10-11T21:40:39Z'
    const expected = new Date(iso).toLocaleString('en-US', {
      month: 'short',
      day: 'numeric',
      hour: 'numeric',
      minute: '2-digit',
      ...VIEWER_CLOCK,
    })
    expect(shortWhen(iso)).toBe(expected)
    expect(shortWhen(iso)).not.toMatch(/2026|:39/)
  })

  it('dashes a missing time', () => {
    expect(shortWhen(null)).toBe('—')
  })
})

describe('relativeTime', () => {
  const now = new Date('2026-10-12T12:00:00Z')
  it('counts back in the largest whole unit', () => {
    expect(relativeTime('2026-10-12T11:59:40Z', now)).toBe('just now')
    expect(relativeTime('2026-10-12T11:55:00Z', now)).toBe('5m ago')
    expect(relativeTime('2026-10-12T09:00:00Z', now)).toBe('3h ago')
    expect(relativeTime('2026-10-09T12:00:00Z', now)).toBe('3d ago')
  })

  it('dashes a missing time', () => {
    expect(relativeTime(null, now)).toBe('—')
  })
})

describe('waitingLine', () => {
  it('names the connection a queued run waits on', () => {
    expect(
      waitingLine(
        run({
          status: 'QUEUED',
          waiting_on: { connection_id: 'c', connection_name: 'Orders DB', limit: 2, reason: 'limit' },
        }),
      ),
    ).toBe('Waiting: Orders DB runs at most 2 at once')
  })

  it('says only the limit when the connection is not named', () => {
    expect(
      waitingLine(
        run({
          status: 'QUEUED',
          waiting_on: { connection_id: null, connection_name: null, limit: 1, reason: 'limit' },
        }),
      ),
    ).toBe('Waiting: its connection runs at most 1 at once')
  })

  it('groups the digits of a large limit', () => {
    expect(
      waitingLine(
        run({
          status: 'QUEUED',
          waiting_on: { connection_id: 'c', connection_name: 'wh', limit: 1000, reason: 'limit' },
        }),
      ),
    ).toBe('Waiting: wh runs at most 1,000 at once')
  })

  it('says nothing for a run that waits on nothing', () => {
    expect(waitingLine(run({ status: 'QUEUED', waiting_on: null }))).toBeNull()
    expect(waitingLine(run({ status: 'QUEUED' }))).toBeNull()
  })
})

describe('a run held by a connection', () => {
  const held = (reason: 'paused' | 'disabled') =>
    run({
      status: 'QUEUED',
      waiting_on: { connection_id: 'c', connection_name: 'Orders DB', limit: null, reason },
    })

  it('shows as paused or disabled, not queued', () => {
    expect(shownStatus(held('paused'))).toBe('PAUSED')
    expect(shownStatus(held('disabled'))).toBe('DISABLED')
    expect(shownStatusClass(held('paused'))).toBe('pill paused')
    expect(shownStatusClass(held('disabled'))).toBe('pill disabled')
  })

  it('shows any other run as it is', () => {
    expect(shownStatus(run({ status: 'QUEUED', waiting_on: null }))).toBe('QUEUED')
    expect(
      shownStatus(
        run({
          status: 'QUEUED',
          waiting_on: { connection_id: 'c', connection_name: 'x', limit: 2, reason: 'limit' },
        }),
      ),
    ).toBe('QUEUED')
    expect(shownStatus(run({ status: 'RUNNING' }))).toBe('RUNNING')
    expect(shownStatusClass(run({ status: 'SUCCEEDED' }))).toBe('pill ok')
  })

  it('says which connection holds it', () => {
    expect(waitingLine(held('paused'))).toBe('Waiting: Orders DB is paused')
    expect(waitingLine(held('disabled'))).toBe('Waiting: Orders DB is disabled')
  })

  it('says its connection, unnamed, for a viewer who may not see pipelines', () => {
    expect(
      waitingLine(
        run({
          status: 'QUEUED',
          waiting_on: { connection_id: null, connection_name: null, limit: null, reason: 'paused' },
        }),
      ),
    ).toBe('Waiting: its connection is paused')
  })
})
