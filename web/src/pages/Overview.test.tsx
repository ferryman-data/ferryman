import { act, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { signInAs } from '../test/signIn'
import { MemoryRouter } from 'react-router-dom'
import Overview from './Overview'
import { api, type Connection, type Job, type Pipeline, type Run, type RunStats } from '../api/client'

afterEach(() => vi.restoreAllMocks())
beforeEach(() => {
  signInAs('ADMIN')
  vi.spyOn(api, 'listJobs').mockResolvedValue([])
})
const noStats: RunStats = {
  succeeded_runs: 0,
  records_read: 0,
  records_inserted: 0,
  records_updated: 0,
  records_deleted: 0,
  counted_since: null,
  changes_counted_since: null,
}

beforeEach(() => {
  vi.spyOn(api, 'listConnections').mockResolvedValue([])
  vi.spyOn(api, 'runStats').mockResolvedValue(noStats)
})

const cell = (label: string) => screen.getByText(label, { selector: '.k' }).closest('.cell') as HTMLElement

const run = (over: Partial<Run> = {}): Run =>
  ({
    id: 'r1',
    pipeline_id: 'p1',
    pipeline_name: 'Demo',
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
  it('takes the record totals from the server, over every successful run, as pipeline detail does', async () => {
    // They used to add up the 50 runs listed below, failed ones included, in the browser.
    vi.spyOn(api, 'runStats').mockResolvedValue({
      succeeded_runs: 40,
      records_read: 48200,
      records_inserted: 310,
      records_updated: 47800,
      records_deleted: 90,
      counted_since: null,
      changes_counted_since: '2026-10-01T10:00:00Z',
    })
    vi.spyOn(api, 'listRuns').mockResolvedValue({
      items: [run({ records_extracted: 999 }), run({ id: 'r2', status: 'FAILED', records_extracted: 5 })],
      total: 2,
    })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(cell('Records read').querySelector('.n')).toHaveTextContent('48,200'))
    expect(cell('Records read').querySelector('.sub')).toHaveTextContent('40 successful runs')
    expect(cell('Inserted').querySelector('.n')).toHaveTextContent('310')
    expect(cell('Updated').querySelector('.n')).toHaveTextContent('47,800')
    expect(cell('Deleted').querySelector('.n')).toHaveTextContent('90')
    expect(cell('Deleted').querySelector('.sub')?.textContent).toMatch(/^since /)
    expect(screen.queryByText('Records extracted')).toBeNull()
  })

  it('shows a bar, not a zero, while the totals load', async () => {
    vi.spyOn(api, 'runStats').mockReturnValue(new Promise(() => {}))
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [run()], total: 1 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(cell('Succeeded')).not.toHaveClass('busy'))
    expect(cell('Records read')).toHaveClass('busy')
    expect(cell('Records read').querySelector('.n')).toHaveTextContent('Loading…')
  })

  it('shows dashes and "not loaded" when the totals failed to load', async () => {
    vi.spyOn(api, 'runStats').mockRejectedValue(new Error('boom'))
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [run()], total: 1 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(cell('Records read').querySelector('.n')).toHaveTextContent('—'))
    expect(cell('Records read')).not.toHaveClass('busy')
    expect(cell('Records read').querySelector('.sub')).toHaveTextContent('not loaded')
  })

  it('counts the connections in a card of their own, eight cards in all', async () => {
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [run()], total: 1 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([{ id: 'p1', name: 'Demo' } as Pipeline])
    vi.spyOn(api, 'listConnections').mockResolvedValue([{ id: 'c1' }, { id: 'c2' }] as Connection[])
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(cell('Connections').querySelector('.n')).toHaveTextContent('2'))
    expect(cell('Connections').querySelector('.sub')).toHaveTextContent('configured')
    expect(document.querySelectorAll('.metric-cards .cell')).toHaveLength(8)
  })

  it('names the jobs that are failing or waiting on a person, each a link to the run', async () => {
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [run()], total: 1 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    vi.spyOn(api, 'listConnections').mockResolvedValue([])
    const last = { id: 'r1', status: 'FAILED', queued_at: null, completed_at: null }
    vi.spyOn(api, 'listJobs').mockResolvedValue([
      { id: 'j1', name: 'nightly', failing_since: '2026-08-08T10:00:00Z', last_run: last },
      {
        id: 'j2',
        name: 'hourly',
        last_run: { ...last, id: 'r2', status: 'RUNNING', waiting_since: '2026-08-08T11:00:00Z' },
      },
      { id: 'j3', name: 'fine', last_run: { ...last, status: 'SUCCEEDED' } },
    ] as Job[])
    render(<Overview />, { wrapper: MemoryRouter })
    expect(await screen.findByText('2 jobs need attention')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'nightly' })).toHaveAttribute('href', '/jobs/j1/runs/r1')
    expect(screen.getByRole('link', { name: 'hourly' })).toHaveAttribute('href', '/jobs/j2/runs/r2')
    expect(screen.queryByRole('link', { name: 'fine' })).toBeNull()
  })

  it('names a failing job of SQL alone, though nothing else has been set up or run', async () => {
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [], total: 0 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    vi.spyOn(api, 'listConnections').mockResolvedValue([])
    const last = { id: 'r1', status: 'FAILED', queued_at: null, completed_at: null }
    vi.spyOn(api, 'listJobs').mockResolvedValue([
      { id: 'j1', name: 'nightly', failing_since: '2026-08-08T10:00:00Z', last_run: last },
    ] as Job[])
    render(<Overview />, { wrapper: MemoryRouter })
    expect(await screen.findByText('A job needs attention')).toBeInTheDocument()
    expect(screen.queryByText('Nothing to monitor yet')).toBeNull()
  })

  it('asks for no jobs of a role that may not view them', async () => {
    signInAs(['runs:view'])
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [run()], total: 1 })
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(cell('Succeeded').querySelector('.n')).toHaveTextContent('1'))
    expect(api.listJobs).not.toHaveBeenCalled()
  })

  it('leaves the connections card out for a role that may not view connections', async () => {
    signInAs(['runs:view'])
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [run()], total: 1 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    const listConnections = vi.spyOn(api, 'listConnections')
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(cell('Succeeded').querySelector('.n')).toHaveTextContent('1'))
    expect(screen.queryByText('Connections', { selector: '.k' })).toBeNull()
    expect(listConnections).not.toHaveBeenCalled()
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
    // These two still count the recent runs listed below, and say so.
    expect(cell('Failed').querySelector('.sub')).toHaveTextContent('of the last 3 runs')
    expect(cell('Succeeded').querySelector('.sub')).toHaveTextContent('of the last 3 runs')
  })

  it('shows no count until its list has answered, and none after it failed', async () => {
    // #277: the strip counted empty stand-ins, so a slow or failed load read "0 configured",
    // "0 failed" and "no runs yet" beside the "could not load" banner.
    let answerPipelines: (p: Pipeline[]) => void = () => {}
    vi.spyOn(api, 'listRuns').mockRejectedValue(new Error('boom'))
    vi.spyOn(api, 'listPipelines').mockReturnValue(new Promise((resolve) => (answerPipelines = resolve)))
    render(<Overview />, { wrapper: MemoryRouter })
    const cell = (k: string) => screen.getByText(k, { selector: '.k' }).closest('.cell') as HTMLElement

    expect(cell('Pipelines')).toHaveClass('busy')
    expect(cell('Pipelines').querySelector('.n')).toHaveTextContent('Loading…')
    await screen.findByRole('alert')
    for (const k of ['Succeeded', 'Failed']) {
      expect(cell(k).querySelector('.n')).toHaveTextContent('—')
      expect(cell(k).querySelector('.sub')).toHaveTextContent('not loaded')
    }
    expect(screen.queryByText('no runs yet')).toBeNull()

    answerPipelines([{ id: 'p1', name: 'Demo' } as Pipeline])
    await waitFor(() => expect(cell('Pipelines').querySelector('.n')).toHaveTextContent('1'))
    expect(cell('Pipelines').querySelector('.sub')).toHaveTextContent('configured')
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
    expect(document.querySelector('.metric-cards')).toBeNull()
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

  it("names each recent run's pipeline, as the run gives it", async () => {
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [run()], total: 1 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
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

  it('reads the jobs again while a job run is going, one of SQL alone too', async () => {
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [run()], total: 1 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    const last = { id: 'r1', status: 'RUNNING', queued_at: null, completed_at: null }
    const job = { id: 'j1', name: 'nightly', last_run: last }
    const jobs = vi
      .spyOn(api, 'listJobs')
      .mockResolvedValueOnce([job] as Job[])
      .mockResolvedValue([
        { ...job, failing_since: '2026-08-08T10:00:00Z', last_run: { ...last, status: 'FAILED' } },
      ] as Job[])
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(jobs).toHaveBeenCalledTimes(1))
    // The first answer is rendered, and the poll it starts set, before the clock moves: nothing
    // on screen says a job run is going, so there is nothing to wait for instead.
    await tick(0)
    expect(screen.queryByText('A job needs attention')).toBeNull()

    await tick(3000)
    expect(await screen.findByText('A job needs attention')).toBeInTheDocument()
    await tick(15000)
    expect(jobs).toHaveBeenCalledTimes(2)
  })
})
