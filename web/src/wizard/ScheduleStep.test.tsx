import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import ScheduleStep from './ScheduleStep'
import type { CatalogOptions } from '../api/client'

const options = {
  schedule_types: [
    { value: 'FIXED_INTERVAL', description: 'every N seconds' },
    { value: 'SLA_DRIVEN', description: 'keep fresh' },
  ],
  run_timeout_default_seconds: 86400,
} as CatalogOptions

function setup(over: Partial<Parameters<typeof ScheduleStep>[0]> = {}) {
  const props = {
    options,
    scheduleType: 'FIXED_INTERVAL',
    intervalSeconds: 900,
    slaSeconds: 3600,
    minIntervalSeconds: 60,
    timed: { times: ['02:00'], timeZone: 'UTC', days: ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] },
    onTimed: vi.fn(),
    runTimeoutSeconds: null as number | null,
    maxRowsPerRun: null as number | null,
    maxRetries: 3,
    retryDelaySeconds: 60,
    name: 'orders → pg-dst',
    from: { connection: 'pg-src', place: 'orders' },
    to: { connection: 'pg-dst' },
    readStrategy: 'FULL_LOAD',
    writeMode: 'MERGE',
    deleteStrategy: 'SOFT_DELETE',
    typeChange: 'REBUILD',
    primaryKey: ['id', 'region'],
    copiedColumns: null,
    readSettings: '',
    targetSettings: [] as { label: string; value: string }[],
    validation: null,
    validationWarning: null,
    lossAccepted: false,
    onLossAccepted: vi.fn(),
    onScheduleType: vi.fn(),
    onInterval: vi.fn(),
    onSla: vi.fn(),
    onMinInterval: vi.fn(),
    onRunTimeout: vi.fn(),
    onMaxRetries: vi.fn(),
    onRetryDelay: vi.fn(),
    onName: vi.fn(),
    lineage: [] as string[],
    ...over,
  }
  render(<ScheduleStep {...props} />)
  return props
}

describe('ScheduleStep summary', () => {
  it('summarizes the route and every behavior choice', () => {
    setup()
    const ends = [...document.querySelectorAll('.summary .route-end')].map((e) => e.textContent)
    expect(ends).toEqual(['pg-src·orders', 'pg-dst'])
    const summary = document.querySelector('.summary')?.textContent ?? ''
    expect(summary).toContain('FULL_LOAD')
    expect(summary).toContain('MERGE')
    expect(summary).toContain('SOFT_DELETE')
    expect(summary).toContain('REBUILD')
    expect(summary).toContain('id, region')
    expect(summary).toContain('Lineage columnsNone')
  })

  it('names the lineage columns chosen', () => {
    setup({ lineage: ['run_id', 'first_seen_at'] })
    expect(document.querySelector('.summary')?.textContent).toContain(
      'Lineage columns_run_id, _first_seen_at',
    )
  })

  const columnsCell = () =>
    [...document.querySelectorAll('.summary dt')].find((d) => d.textContent === 'Columns')?.nextElementSibling
      ?.textContent

  it('says every column is copied, any added later too, when none is left out', () => {
    setup()
    expect(columnsCell()).toBe('Every column, and any the source adds later')
  })

  it('names the columns copied when some are left out', () => {
    setup({ copiedColumns: ['id', 'region', 'total'] })
    expect(columnsCell()).toBe('id, region, total')
  })

  it("shows the destination's own choices in words", () => {
    setup({ targetSettings: [{ label: 'Names', value: 'Upper snake case' }] })
    const names = [...document.querySelectorAll('.summary dt')].find((d) => d.textContent === 'Names')
    expect(names?.nextElementSibling?.textContent).toBe('Upper snake case')
  })

  it("shows the source's read settings, and no row for a source with none", () => {
    const row = () =>
      [...document.querySelectorAll('.summary dt')].find((d) => d.textContent === 'Read settings')
    setup()
    expect(row()).toBeUndefined()
    cleanup()
    setup({ readSettings: 'File format: CSV · Files per run: 2' })
    expect(row()?.nextElementSibling?.textContent).toBe('File format: CSV · Files per run: 2')
  })

  // UX-28: the summary read "FIXED_INTERVAL · 900s" right under a picker that says 15m.
  const scheduleCell = () =>
    [...document.querySelectorAll('.summary dt')].find((d) => d.textContent === 'Schedule')
      ?.nextElementSibling?.textContent

  it('reads a fixed schedule as its cadence', () => {
    setup()
    expect(scheduleCell()).toBe('every 15m')
  })

  it('reads an SLA schedule as its SLA', () => {
    setup({ scheduleType: 'SLA_DRIVEN', slaSeconds: 14400 })
    expect(scheduleCell()).toBe('SLA 4h')
  })

  const limitCell = () =>
    [...document.querySelectorAll('.summary dt')].find((d) => d.textContent === 'Time limit')
      ?.nextElementSibling?.textContent

  it("reads an unset time limit as the deployment's default", () => {
    setup()
    expect(limitCell()).toBe('24h (default)')
  })

  it('reads a chosen time limit as its length', () => {
    setup({ runTimeoutSeconds: 21600 })
    expect(limitCell()).toBe('6h')
  })

  it('reports a time limit choice, and the default as null', () => {
    const p = setup({ runTimeoutSeconds: 3600 })
    const limit = within(screen.getByRole('group', { name: 'Stop a run after' }))
    fireEvent.click(limit.getByRole('button', { name: '6h' }))
    expect(p.onRunTimeout).toHaveBeenLastCalledWith(21600)
    fireEvent.click(limit.getByRole('button', { name: 'Default (24h)' }))
    expect(p.onRunTimeout).toHaveBeenLastCalledWith(null)
  })

  it('sums up the rows per run of an INCREMENTAL read only', () => {
    const cell = () =>
      [...document.querySelectorAll('.summary dt')].find((d) => d.textContent === 'Rows per run')
        ?.nextElementSibling?.textContent
    setup({ readStrategy: 'FULL_LOAD', maxRowsPerRun: null })
    expect(cell()).toBeUndefined()
    cleanup()
    setup({ readStrategy: 'INCREMENTAL', maxRowsPerRun: null })
    expect(cell()).toBe('No cap')
    cleanup()
    setup({ readStrategy: 'INCREMENTAL', maxRowsPerRun: 1000 })
    expect(cell()).toBe((1000).toLocaleString('en-US'))
  })

  it('sums up the retries', () => {
    const cell = () =>
      [...document.querySelectorAll('.summary dt')].find((d) => d.textContent === 'Retries')
        ?.nextElementSibling?.textContent
    setup()
    expect(cell()).toBe('3 times, after 1m, 2m and 4m')
    cleanup()
    setup({ maxRetries: 0 })
    expect(cell()).toBe('Not retried')
  })

  it('reports name edits', () => {
    const p = setup()
    fireEvent.change(screen.getByLabelText('Pipeline name *'), { target: { value: 'nightly' } })
    expect(p.onName).toHaveBeenCalledWith('nightly')
  })
})

describe('ScheduleStep pre-flight feedback', () => {
  it('says nothing until validation has run, in a status already on the page', () => {
    // #282: the answer arrives after the step opened, and the line had no role at all.
    setup()
    expect(screen.queryByText(/Pre-flight/)).toBeNull()
    expect(screen.getByRole('status')).toBeEmptyDOMElement()
  })

  it('confirms a passing pre-flight in words, with an icon and no glyph', () => {
    setup({ validation: { valid: true, errors: [] } })
    const status = screen.getByRole('status')
    expect(status).toHaveTextContent(/^Pre-flight passed$/)
    expect(status.querySelector('svg[aria-hidden="true"]')).not.toBeNull()
  })

  it('lists every reason a pre-flight failed', () => {
    setup({ validation: { valid: false, errors: ['no primary key', 'bad mode'] } })
    expect(screen.getByRole('status')).toHaveTextContent(/^Pre-flight failed: no primary key; bad mode$/)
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

describe('ScheduleStep data loss', () => {
  const loss = {
    column: 'at',
    kind: 'FRACTION_CUT' as const,
    from: 'timestamp(7) without time zone',
    to: 'timestamp without time zone',
    key: true,
  }

  it('lists what the destination holds less of and asks for it to be accepted', () => {
    const props = setup({ validation: { valid: true, errors: [], data_loss: [loss] } })
    const note = screen.getByRole('note')
    expect(note).toHaveTextContent('1 column will lose data at the destination')
    expect(within(note).getByRole('cell', { name: 'Key' })).toBeInTheDocument()
    expect(note).toHaveTextContent(
      'A key column that loses data can make two source rows one at the destination.',
    )
    fireEvent.click(screen.getByRole('switch', { name: 'Accept the data loss' }))
    expect(props.onLossAccepted).toHaveBeenCalledWith(true)
  })

  it('shows nothing when nothing is lost', () => {
    setup({ validation: { valid: true, errors: [], data_loss: [] } })
    expect(screen.queryByRole('switch', { name: 'Accept the data loss' })).not.toBeInTheDocument()
  })
})
