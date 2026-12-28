import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { signInAs } from '../test/signIn'
import { MemoryRouter, useLocation } from 'react-router-dom'
import Overview from './Overview'
import {
  api,
  type Connection,
  type Job,
  type Pipeline,
  type Run,
  type RunCounts,
  type RunStats,
} from '../api/client'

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

// The window's counts as the server gives them: one successful run unless a test says otherwise.
const counts = (over: Partial<RunCounts> = {}): RunCounts => ({
  checked_at: '2026-08-08T10:07:00Z',
  window: '4h',
  since: '2026-08-08T06:15:00Z',
  bucket_seconds: 900,
  latest_run_at: '2026-08-08T10:00:00Z',
  succeeded: 1,
  failed: 0,
  canceled: 0,
  active: 0,
  buckets: [],
  ...over,
})
// Before any run: nothing counted, and no newest run to name.
const noRuns = counts({ succeeded: 0, latest_run_at: null })

beforeEach(() => {
  vi.spyOn(api, 'listConnections').mockResolvedValue([])
  vi.spyOn(api, 'runStats').mockResolvedValue(noStats)
  vi.spyOn(api, 'runCounts').mockResolvedValue(counts())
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
    vi.spyOn(api, 'listConnections').mockResolvedValue([
      { id: 'c1', roles: ['source'] },
      { id: 'c2', roles: ['destination'] },
    ] as Connection[])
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
    vi.spyOn(api, 'runCounts').mockResolvedValue(noRuns)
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

  it("counts the window's runs as the server counted them, and says which window", async () => {
    // They counted the latest 50 runs in the browser, whenever those ran. A configuration error
    // is a failure for triage, though it never retries: the server's `failed` holds both.
    vi.spyOn(api, 'runCounts').mockResolvedValue(counts({ succeeded: 1200, failed: 2, active: 3 }))
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [run()], total: 1205 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(cell('Failed').querySelector('.n')).toHaveTextContent('2'))
    expect(cell('Succeeded').querySelector('.n')).toHaveTextContent('1,200')
    expect(cell('Failed').querySelector('.sub')).toHaveTextContent('in the last 4 hours')
    expect(cell('Succeeded').querySelector('.sub')).toHaveTextContent('in the last 4 hours')
    expect(screen.getByRole('heading', { name: 'Recent runs · 3 in flight' })).toBeInTheDocument()
  })

  it('lists the runs from where the counts say the window begins, a page at a time', async () => {
    // One clock for both: asked from the browser's own "four hours ago", a run could be counted
    // and not listed.
    const list = vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [run()], total: 40 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Overview />, { wrapper: MemoryRouter })
    await screen.findByText('Demo')
    expect(api.runCounts).toHaveBeenLastCalledWith('4h')
    expect(list).toHaveBeenLastCalledWith({ limit: 15, offset: 0, queuedAfter: '2026-08-08T06:15:00Z' })
    expect(screen.getByText('1–15 of 40')).toBeInTheDocument()

    fireEvent.click(screen.getByText('Next'))
    await waitFor(() =>
      expect(list).toHaveBeenLastCalledWith({ limit: 15, offset: 15, queuedAfter: '2026-08-08T06:15:00Z' }),
    )
  })

  it('takes the window from its toggle, keeps it in the address and goes back to the first page', async () => {
    const asked = vi
      .spyOn(api, 'runCounts')
      .mockImplementation(async (window) =>
        counts({ window, since: window === '24h' ? '2026-08-07T11:00:00Z' : '2026-08-08T06:15:00Z' }),
      )
    const list = vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [run()], total: 40 })
    const pipelines = vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    let search = ''
    const Where = () => {
      search = useLocation().search
      return null
    }
    render(
      <MemoryRouter initialEntries={['/?page=2']}>
        <Overview />
        <Where />
      </MemoryRouter>,
    )
    await screen.findByText('Demo')
    expect(screen.getByRole('radio', { name: '4 h' })).toBeChecked()

    fireEvent.click(screen.getByRole('radio', { name: '24 h' }))
    await waitFor(() => expect(asked).toHaveBeenLastCalledWith('24h'))
    await waitFor(() =>
      expect(list).toHaveBeenLastCalledWith({ limit: 15, offset: 0, queuedAfter: '2026-08-07T11:00:00Z' }),
    )
    expect(search).toBe('?window=24h')
    // Another window of runs asks for no pipelines again.
    expect(pipelines).toHaveBeenCalledTimes(1)
    await waitFor(() =>
      expect(cell('Failed').querySelector('.sub')).toHaveTextContent('in the last 24 hours'),
    )

    // The default is never written.
    fireEvent.click(screen.getByRole('radio', { name: '4 h' }))
    await waitFor(() => expect(search).toBe(''))
  })

  it('takes no window from the address but the three it offers', async () => {
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [run()], total: 1 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(
      <MemoryRouter initialEntries={['/?window=7d']}>
        <Overview />
      </MemoryRouter>,
    )
    await screen.findByText('Demo')
    expect(api.runCounts).toHaveBeenLastCalledWith('4h')
  })

  it('says when the last run was, and offers a day, when the window holds none', async () => {
    // A deployment whose pipelines run nightly has nothing in four hours: an empty table alone
    // read as "nothing has ever run".
    vi.spyOn(api, 'runCounts').mockResolvedValue(counts({ succeeded: 0 }))
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [], total: 0 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([{ id: 'p1', name: 'Demo' } as Pipeline])
    render(<Overview />, { wrapper: MemoryRouter })
    expect(await screen.findByText('No runs in the last 4 hours')).toBeInTheDocument()
    expect(screen.getByText(/^The last run was queued /)).toBeInTheDocument()
    expect(screen.queryByText('Nothing to monitor yet')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Show the last 24 hours' }))
    await waitFor(() => expect(api.runCounts).toHaveBeenLastCalledWith('24h'))
    expect(await screen.findByText('No runs in the last 24 hours')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Show the last 24 hours' })).toBeNull()
  })

  it('shows no count until its list has answered, and none after it failed', async () => {
    // #277: the strip counted empty stand-ins, so a slow or failed load read "0 configured",
    // "0 failed" and "no runs yet" beside the "could not load" banner.
    let answerPipelines: (p: Pipeline[]) => void = () => {}
    vi.spyOn(api, 'runCounts').mockRejectedValue(new Error('boom'))
    const list = vi.spyOn(api, 'listRuns')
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
    // The list is asked from where the counts begin: with none, it is not asked, and says nothing
    // is on its way.
    expect(list).not.toHaveBeenCalled()
    expect(screen.queryByText('Loading…', { selector: 'td *' })).toBeNull()
    expect(screen.getAllByRole('alert')).toHaveLength(1)

    answerPipelines([{ id: 'p1', name: 'Demo' } as Pipeline])
    await waitFor(() => expect(cell('Pipelines').querySelector('.n')).toHaveTextContent('1'))
    expect(cell('Pipelines').querySelector('.sub')).toHaveTextContent('configured')
  })

  it('renders zeros rather than blanks when pipelines have no runs yet', async () => {
    vi.spyOn(api, 'runCounts').mockResolvedValue(noRuns)
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [], total: 0 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([{ id: 'p1', name: 'Demo' } as Pipeline])
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getAllByText('0').length).toBeGreaterThan(0))
    // UX-34: the count read "last 0 runs" as a bare note.
    expect(screen.queryByText(/last 0 runs/)).toBeNull()
  })

  // UX-34: an empty install showed a dashboard of zeros with no first step.
  it('points a fresh install at its first connection', async () => {
    vi.spyOn(api, 'runCounts').mockResolvedValue(noRuns)
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [], total: 0 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Overview />, { wrapper: MemoryRouter })
    expect(await screen.findByRole('link', { name: 'Add a connection' })).toHaveAttribute(
      'href',
      '/connections/new',
    )
    expect(document.querySelector('.metric-cards')).toBeNull()
  })

  it('asks for the connection still missing before a pipeline', async () => {
    vi.spyOn(api, 'runCounts').mockResolvedValue(noRuns)
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [], total: 0 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    vi.spyOn(api, 'listConnections').mockResolvedValue([{ id: 'c1', roles: ['source'] } as Connection])
    render(<Overview />, { wrapper: MemoryRouter })
    expect(await screen.findByText(/Next, add a destination connection\./)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Add a connection' })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'New pipeline' })).toBeNull()
  })

  it('points at the first pipeline once there is a source and a destination', async () => {
    vi.spyOn(api, 'runCounts').mockResolvedValue(noRuns)
    vi.spyOn(api, 'listRuns').mockResolvedValue({ items: [], total: 0 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    vi.spyOn(api, 'listConnections').mockResolvedValue([
      { id: 'c1', roles: ['source', 'destination'] } as Connection,
    ])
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
    // Whether a run is in flight is the counts' word: one may be past the page of the list shown.
    vi.spyOn(api, 'runCounts')
      .mockResolvedValueOnce(counts({ succeeded: 0, active: 1 }))
      .mockResolvedValue(counts())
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

  it('follows a run the list holds though the counts, asked first, say none is in flight', async () => {
    vi.spyOn(api, 'runCounts').mockResolvedValue(counts())
    const list = vi
      .spyOn(api, 'listRuns')
      .mockResolvedValueOnce({ items: [run({ status: 'QUEUED', completed_at: null })], total: 1 })
      .mockResolvedValue({ items: [run({ status: 'SUCCEEDED' })], total: 1 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Overview />, { wrapper: MemoryRouter })
    await waitFor(() => expect(list).toHaveBeenCalledTimes(1))
    await tick(0)

    await tick(3000)
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2))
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
