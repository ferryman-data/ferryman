import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import ScheduleStep from './ScheduleStep'
import type { CatalogOptions, Connection } from '../api/client'

const options = {
  schedule_types: [
    { value: 'FIXED_INTERVAL', description: 'every N seconds' },
    { value: 'SLA_DRIVEN', description: 'keep fresh' },
  ],
} as CatalogOptions

function setup(over: Partial<Parameters<typeof ScheduleStep>[0]> = {}) {
  const props = {
    options,
    scheduleType: 'FIXED_INTERVAL',
    intervalSeconds: 900,
    slaSeconds: 3600,
    minIntervalSeconds: 60,
    name: 'orders → pg-dst',
    sourceConn: { id: 's1', name: 'pg-src' } as Connection,
    destConn: { id: 'd1', name: 'pg-dst' } as Connection,
    stream: 'orders',
    readStrategy: 'FULL_LOAD',
    writeMode: 'MERGE',
    deleteStrategy: 'SOFT_DELETE',
    primaryKey: ['id', 'region'],
    validation: null,
    validationWarning: null,
    onScheduleType: vi.fn(),
    onInterval: vi.fn(),
    onSla: vi.fn(),
    onMinInterval: vi.fn(),
    onName: vi.fn(),
    ...over,
  }
  render(<ScheduleStep {...props} />)
  return props
}

describe('ScheduleStep summary', () => {
  it('summarises the route and every behaviour choice', () => {
    setup()
    expect(screen.getByText('pg-src.orders')).toBeInTheDocument()
    expect(screen.getByText('pg-dst')).toBeInTheDocument()
    const summary = document.querySelector('.summary')?.textContent ?? ''
    expect(summary).toContain('FULL_LOAD')
    expect(summary).toContain('MERGE')
    expect(summary).toContain('SOFT_DELETE')
    expect(summary).toContain('id, region')
  })

  it('appends the interval for a fixed schedule', () => {
    setup()
    expect(screen.getByText('FIXED_INTERVAL · 900s')).toBeInTheDocument()
  })

  it('shows the bare schedule type for SLA_DRIVEN', () => {
    setup({ scheduleType: 'SLA_DRIVEN' })
    // The value also appears as a schedule card, so read the summary cell specifically.
    const summary = document.querySelector('.summary')
    expect(summary?.textContent).toContain('SLA_DRIVEN')
    expect(summary?.textContent).not.toContain('SLA_DRIVEN ·')
  })

  it('reports name edits', () => {
    const p = setup()
    fireEvent.change(screen.getByLabelText('Pipeline name'), { target: { value: 'nightly' } })
    expect(p.onName).toHaveBeenCalledWith('nightly')
  })
})

describe('ScheduleStep pre-flight feedback', () => {
  it('says nothing until validation has run', () => {
    setup()
    expect(screen.queryByText(/Pre-flight/)).toBeNull()
  })

  it('confirms a passing pre-flight', () => {
    setup({ validation: { valid: true, errors: [] } })
    expect(screen.getByText('✓ Pre-flight passed')).toBeInTheDocument()
  })

  it('lists every reason a pre-flight failed', () => {
    setup({ validation: { valid: false, errors: ['no primary key', 'bad mode'] } })
    expect(screen.getByText('✕ no primary key; bad mode')).toBeInTheDocument()
  })

  it('shows the warning when pre-flight could not run at all', () => {
    setup({ validationWarning: 'Pre-flight validation could not run' })
    expect(screen.getByText('Pre-flight validation could not run')).toBeInTheDocument()
  })
})
