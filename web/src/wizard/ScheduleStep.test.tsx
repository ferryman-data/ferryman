import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import ScheduleStep from './ScheduleStep'
import type { CatalogOptions } from '../api/client'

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
    from: { connection: 'pg-src', place: 'orders' },
    to: { connection: 'pg-dst' },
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
    const ends = [...document.querySelectorAll('.summary .route-end')].map((e) => e.textContent)
    expect(ends).toEqual(['pg-src·orders', 'pg-dst'])
    const summary = document.querySelector('.summary')?.textContent ?? ''
    expect(summary).toContain('FULL_LOAD')
    expect(summary).toContain('MERGE')
    expect(summary).toContain('SOFT_DELETE')
    expect(summary).toContain('id, region')
  })

  // UX-28: the summary read "FIXED_INTERVAL · 900s" right under a picker that says 15m.
  const scheduleCell = () =>
    [...document.querySelectorAll('.summary dt')].find((d) => d.textContent === 'Schedule')?.nextElementSibling
      ?.textContent

  it('reads a fixed schedule as its cadence', () => {
    setup()
    expect(scheduleCell()).toBe('every 15m')
  })

  it('reads an SLA schedule as its SLA', () => {
    setup({ scheduleType: 'SLA_DRIVEN', slaSeconds: 14400 })
    expect(scheduleCell()).toBe('SLA 4h')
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

describe('ScheduleStep route', () => {
  it('says where the data comes from and where it goes, as given', () => {
    setup({
      from: { connection: 'pg-src', place: 'sales.orders' },
      to: { connection: 'warehouse', place: 'archive.orders_copy' },
    })
    const ends = [...document.querySelectorAll('.spec .route-end')].map((e) => e.textContent)
    expect(ends).toEqual(['pg-src·sales.orders', 'warehouse·archive.orders_copy'])
  })
})
