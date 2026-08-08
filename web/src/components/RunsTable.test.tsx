import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import RunsTable from './RunsTable'
import type { Run } from '../api/client'

function run(over: Partial<Run> = {}): Run {
  return {
    id: 'r1',
    pipeline_id: 'p1',
    status: 'SUCCEEDED',
    attempt: 1,
    worker_id: 'w1',
    queued_at: '2026-08-08T10:00:00Z',
    started_at: '2026-08-08T10:00:05Z',
    staged_at: '2026-08-08T10:00:20Z',
    completed_at: '2026-08-08T10:00:30Z',
    records_extracted: 100,
    records_written: 90,
    records_skipped: 10,
    error_message: null,
    checkpoint_data: null,
    ...over,
  } as Run
}

describe('RunsTable', () => {
  it('shows the pipeline column only when a name resolver is supplied', () => {
    const { rerender } = render(<RunsTable runs={[run()]} />)
    expect(screen.queryByText('Pipeline')).toBeNull()

    rerender(<RunsTable runs={[run()]} pipelineName={() => 'Demo'} />)
    expect(screen.getByText('Pipeline')).toBeInTheDocument()
    expect(screen.getByText('Demo')).toBeInTheDocument()
  })

  it('renders record counts, using a dash for zero', () => {
    render(<RunsTable runs={[run({ records_extracted: 0, records_written: 5, records_skipped: 0 })]} />)
    expect(screen.getByText('5')).toBeInTheDocument()
    expect(screen.getAllByText('—').length).toBeGreaterThan(0)
  })

  it('expands a row to reveal detail, and collapses it again', () => {
    render(<RunsTable runs={[run()]} />)
    expect(screen.queryByText(/worker w1/)).toBeNull()

    fireEvent.click(screen.getByText('Succeeded'))
    expect(screen.getByText(/worker w1/)).toBeInTheDocument()

    fireEvent.click(screen.getByText('Succeeded'))
    expect(screen.queryByText(/worker w1/)).toBeNull()
  })

  it('shows only one expanded row at a time', () => {
    render(<RunsTable runs={[run(), run({ id: 'r2', worker_id: 'w2' })]} />)
    const rows = screen.getAllByText('Succeeded')

    fireEvent.click(rows[0])
    expect(screen.getByText(/worker w1/)).toBeInTheDocument()

    fireEvent.click(rows[1])
    expect(screen.getByText(/worker w2/)).toBeInTheDocument()
    expect(screen.queryByText(/worker w1/)).toBeNull()
  })

  it('surfaces the error message for a failed run', () => {
    render(<RunsTable runs={[run({ status: 'FAILED', error_message: 'boom: connection refused' })]} />)
    fireEvent.click(screen.getByText('Failed'))
    expect(screen.getByText(/connection refused/)).toBeInTheDocument()
  })

  it('renders checkpoint data when present', () => {
    render(<RunsTable runs={[run({ checkpoint_data: { cursor_column: 'updated_at' } })]} />)
    fireEvent.click(screen.getByText('Succeeded'))
    expect(screen.getByText(/cursor_column/)).toBeInTheDocument()
  })

  it('renders an empty table without crashing', () => {
    render(<RunsTable runs={[]} />)
    expect(screen.getByText('Status')).toBeInTheDocument()
  })
})
