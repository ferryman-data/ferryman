import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Runs from './Runs'
import { api, type CatalogOptions, type Pipeline, type Run } from '../api/client'

afterEach(() => vi.restoreAllMocks())

const run = (over: Partial<Run> = {}): Run =>
  ({
    id: 'r1',
    pipeline_id: 'p1',
    status: 'SUCCEEDED',
    attempt: 1,
    worker_id: 'w1',
    queued_at: '2026-08-08T10:00:00Z',
    started_at: '2026-08-08T10:00:05Z',
    staged_at: '2026-08-08T10:00:20Z',
    completed_at: '2026-08-08T10:00:30Z',
    records_extracted: 10,
    records_written: 10,
    records_skipped: 0,
    error_message: null,
    checkpoint_data: null,
    ...over,
  }) as Run

const options = {
  read_strategies: [],
  write_modes: [],
  delete_strategies: [],
  schedule_types: [],
  run_statuses: [{ value: 'FAILED', description: 'broke' }],
  constraints: {},
} as unknown as CatalogOptions

function stub(total = 1, items = [run()]) {
  const listRuns = vi.spyOn(api, 'listRuns').mockResolvedValue({ items, total })
  vi.spyOn(api, 'listPipelines').mockResolvedValue([{ id: 'p1', name: 'Demo' } as Pipeline])
  vi.spyOn(api, 'catalogOptions').mockResolvedValue(options)
  return listRuns
}

describe('Runs page', () => {
  it('requests the first page with the default size', async () => {
    const listRuns = stub()
    render(<Runs />)
    await waitFor(() =>
      expect(listRuns).toHaveBeenCalledWith(
        expect.objectContaining({ limit: 10, offset: 0, status: undefined, pipeline_id: undefined }),
      ),
    )
  })

  it('resolves the pipeline name for each run', async () => {
    stub()
    render(<Runs />)
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
  })

  it('passes a status filter through to the API', async () => {
    const listRuns = stub()
    render(<Runs />)
    await waitFor(() => expect(screen.getByLabelText('Filter by status')).toBeInTheDocument())

    fireEvent.click(screen.getByLabelText('Filter by status'))
    await waitFor(() => expect(document.querySelectorAll('[role=option]').length).toBeGreaterThan(0))
    const failed = [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
      (o) => o.textContent === 'FAILED',
    )
    fireEvent.click(failed as HTMLElement)

    await waitFor(() =>
      expect(listRuns).toHaveBeenLastCalledWith(expect.objectContaining({ status: 'FAILED' })),
    )
  })

  it('offsets the request when paging forward', async () => {
    const listRuns = stub(25, [run()])
    render(<Runs />)
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())

    fireEvent.click(screen.getByText('Next'))
    await waitFor(() =>
      expect(listRuns).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 10 })),
    )
  })

  it('surfaces a load failure', async () => {
    vi.spyOn(api, 'listRuns').mockRejectedValue(new Error('gateway timeout'))
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    vi.spyOn(api, 'catalogOptions').mockResolvedValue(options)
    render(<Runs />)
    await waitFor(() => expect(screen.getByText(/gateway timeout/)).toBeInTheDocument())
  })
})
