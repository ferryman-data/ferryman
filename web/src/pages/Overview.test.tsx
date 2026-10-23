import { act, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { signInAs } from '../test/signIn'
import { MemoryRouter } from 'react-router-dom'
import Overview from './Overview'
import { api, type Connection, type Pipeline, type Run } from '../api/client'

afterEach(() => vi.restoreAllMocks())
beforeEach(() => {
  signInAs('ADMIN')
})
beforeEach(() => {
  vi.spyOn(api, 'listConnections').mockResolvedValue([])
})

const run = (over: Partial<Run> = {}): Run =>
  ({
    id: 'r1',
    pipeline_id: 'p1',
    status: 'SUCCEEDED',
    attempt: 1,
    worker_id: 'w1',
    queued_at: '2026-08-08T10:00:00Z',
    started_at: '2026-08-08T10:00:05Z',
    staged_at: null,
    completed_at: '2026-08-08T10:00:30Z',
    records_extracted: 100,
    records_written: 90,
    records_skipped: 0,
    records_inserted: null,
    records_updated: null,
    records_deleted: null,
    error_message: null,
    checkpoint_data: null,
    ...over,
  }) as Run

describe('Overview metrics', () => {
  it('totals extracted and written across runs', async () => {
    vi.spyOn(api, 'listRuns').mockResolvedValue({
      items: [run(), run({ id: 'r2', records_extracted: 50, records_written: 25 })],
      total: 2,
    })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText('150')).toBeInTheDocument())
    expect(screen.getByText('115')).toBeInTheDocument()
  })

  it('counts failures including CONFIG_ERROR', async () => {
    vi.spyOn(api, 'listRuns').mockResolvedValue({
      items: [
        run({ id: 'r1', status: 'FAILED' }),
        run({ id: 'r2', status: 'CONFIG_ERROR' }),
        run({ id: 'r3', status: 'SUCCEEDED' }),
      ],
      total: 3,
    })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Overview />, { wrapper: MemoryRouter })
    // A terminal config error is a failure for triage purposes even though it never retries.
    await waitFor(() =>
      expect(
        screen.getByText('Failed', { selector: '.k' }).closest('.cell')?.querySelector('.n'),
      ).toHaveTextContent('2'),
    )
    expect(screen.getByText('Totals over the last 3 runs.')).toBeInTheDocument()
  })

  it('renders zeros rather than blanks when pipelines have no runs yet', async () => {
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [], total: 0 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([{ id: 'p1', name: 'Demo' } as Pipeline])
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getAllByText('0').length).toBeGreaterThan(0))
    // UX-34: the count read "last 0 runs" as a bare note.
    expect(screen.queryByText(/last 0 runs/)).toBeNull()
  })

  // UX-34: an empty install showed a dashboard of zeros with no first step.
  it('points a fresh install at its first connection', async () => {
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [], total: 0 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Overview />, { wrapper: MemoryRouter })
    expect(await screen.findByRole('link', { name: 'Add a connection' })).toHaveAttribute(
      'href',
      '/connections/new',
    )
    expect(document.querySelector('.metric-strip')).toBeNull()
  })

  it('points at the first pipeline once a connection exists', async () => {
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [], total: 0 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    vi.spyOn(api, 'listConnections').mockResolvedValue([{ id: 'c1' } as Connection])
    render(<Overview />, { wrapper: MemoryRouter })
    expect(await screen.findByRole('link', { name: 'New pipeline' })).toHaveAttribute(
      'href',
      '/pipelines/new',
    )
  })

  it('surfaces a load failure instead of showing an empty dashboard', async () => {
    vi.spyOn(api, 'listRuns').mockRejectedValue(new Error('backend down'))
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText(/backend down/)).toBeInTheDocument())
  })

  it('resolves pipeline names for the recent-runs table', async () => {
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [run()], total: 1 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([{ id: 'p1', name: 'Demo' } as Pipeline])
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
  })
})

describe('Overview follows a run in flight', () => {
  const tick = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms)
    })
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('refreshes the recent runs while one is in flight, and stops once it finishes', async () => {
    const list = vi
      .spyOn(api, 'listRuns')
      .mockResolvedValueOnce({ items: [run({ status: 'RUNNING', completed_at: null })], total: 1 })
      .mockResolvedValue({ items: [run({ status: 'SUCCEEDED' })], total: 1 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByRole('progressbar')).toBeInTheDocument())

    await tick(3000)
    await waitFor(() => expect(screen.queryByRole('progressbar')).toBeNull())
    expect(list).toHaveBeenCalledTimes(2)

    await tick(15000)
    expect(list).toHaveBeenCalledTimes(2)
  })
})
