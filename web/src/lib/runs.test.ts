import { describe, expect, it } from 'vitest'
import type { Run } from '../api/client'
import {
  formatBetween,
  formatDuration,
  isRetryable,
  pipelineStatusClass,
  statusClass,
  statusLabel,
} from './runs'

function run(over: Partial<Run>): Run {
  return {
    id: 'r',
    pipeline_id: 'p',
    status: 'SUCCEEDED',
    attempt: 1,
    worker_id: null,
    queued_at: null,
    started_at: null,
    staged_at: null,
    completed_at: null,
    records_extracted: 0,
    records_written: 0,
    records_skipped: 0,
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
  it('colours paused with warn rather than the muted cancelled style', () => {
    expect(pipelineStatusClass('PAUSED')).toBe('pill paused')
    expect(pipelineStatusClass('ACTIVE')).toBe('pill ok')
    expect(pipelineStatusClass('ARCHIVED')).toBe('pill cancelled')
    expect(pipelineStatusClass('CONFIG_ERROR')).toBe('pill fail')
  })
})

describe('pipelineStatusClass — disabled', () => {
  it('gives disabled its own class, distinct from paused and cancelled', () => {
    expect(pipelineStatusClass('DISABLED')).toBe('pill disabled')
    expect(pipelineStatusClass('PAUSED')).toBe('pill paused')
    expect(pipelineStatusClass('ARCHIVED')).toBe('pill cancelled')
  })
})
