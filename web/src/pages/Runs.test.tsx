import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { signInAs } from '../test/signIn'
import { MemoryRouter, useLocation } from 'react-router-dom'
import Runs from './Runs'
import { api, type Pipeline, type Run } from '../api/client'

afterEach(() => vi.restoreAllMocks())
beforeEach(() => {
  signInAs('ADMIN')
})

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
    staged_at: '2026-08-08T10:00:20Z',
    completed_at: '2026-08-08T10:00:30Z',
    records_extracted: 10,
    records_written: 10,
    records_skipped: 0,
    records_inserted: null,
    records_updated: null,
    records_deleted: null,
    error_message: null,
    checkpoint_data: null,
    ...over,
  }) as Run

function stub(total = 1, items = [run()]) {
  const listRuns = vi.spyOn(api, 'listRuns').mockResolvedValue({ items, total })
  vi.spyOn(api, 'listPipelines').mockResolvedValue([{ id: 'p1', name: 'Demo' } as Pipeline])
  return listRuns
}

it('keeps a pipelines load failure when the runs request succeeds afterwards', async () => {
  // Both requests wrote the one error slot, and a successful runs fetch cleared it.
  let resolveRuns: (v: { items: Run[]; total: number }) => void = () => {}
  vi.spyOn(api, 'listRuns').mockImplementation(() => new Promise((r) => (resolveRuns = r)))
  vi.spyOn(api, 'listPipelines').mockRejectedValue(new Error('boom'))
  const { container } = render(<Runs />, { wrapper: MemoryRouter })
  await waitFor(() => expect(container.querySelector('p.error')?.textContent).toMatch(/pipelines/))
  await act(async () => resolveRuns({ items: [run()], total: 1 }))
  expect(container.querySelector('p.error')?.textContent).toMatch(/pipelines/)
})

describe('Runs page', () => {
  it('requests the first page with the default size', async () => {
    const listRuns = stub()
    render(<Runs />, { wrapper: MemoryRouter })
    await waitFor(() =>
      expect(listRuns).toHaveBeenCalledWith(
        expect.objectContaining({ limit: 10, offset: 0, status: undefined, pipeline_id: undefined }),
      ),
    )
  })

  it("names each run's pipeline, as the run gives it", async () => {
    stub()
    render(<Runs />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
  })

  it('passes a status filter through to the API', async () => {
    const listRuns = stub()
    render(<Runs />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByLabelText('Filter by status')).toBeInTheDocument())

    fireEvent.click(screen.getByLabelText('Filter by status'))
    await waitFor(() => expect(document.querySelectorAll('[role=option]').length).toBeGreaterThan(0))
    const failed = [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
      (o) => o.querySelector('.select-label')?.textContent === 'Failed',
    )
    fireEvent.click(failed as HTMLElement)

    await waitFor(() =>
      expect(listRuns).toHaveBeenLastCalledWith(
        expect.objectContaining({ status: ['FAILED', 'CONFIG_ERROR'] }),
      ),
    )
  })

  it('passes the floors through to the API, keeps them in the address and clears them', async () => {
    const listRuns = stub(25, [run()])
    render(
      <MemoryRouter initialEntries={['/runs?min_rows=1000&page=2']}>
        <Runs />
      </MemoryRouter>,
    )
    await waitFor(() =>
      expect(listRuns).toHaveBeenLastCalledWith(
        expect.objectContaining({ minRows: 1000, minSeconds: undefined, offset: 10 }),
      ),
    )
    expect(
      screen.getByRole('spinbutton', { name: 'Only runs that extracted at least this many rows' }),
    ).toHaveValue(1000)

    // A new floor goes back to the first page.
    listRuns.mockResolvedValue({ items: [], total: 0 })
    fireEvent.change(
      screen.getByRole('spinbutton', { name: 'Only runs that took at least this many seconds' }),
      {
        target: { value: '30' },
      },
    )
    await waitFor(() =>
      expect(listRuns).toHaveBeenLastCalledWith(
        expect.objectContaining({ minRows: 1000, minSeconds: 30, offset: 0 }),
      ),
    )
    fireEvent.click(await screen.findByRole('button', { name: 'Clear filters' }))
    await waitFor(() =>
      expect(listRuns).toHaveBeenLastCalledWith(
        expect.objectContaining({ minRows: undefined, minSeconds: undefined }),
      ),
    )
  })

  it('asks for no floor an address holds that is no whole number', async () => {
    const listRuns = stub()
    render(
      <MemoryRouter initialEntries={['/runs?min_rows=many&min_seconds=-3']}>
        <Runs />
      </MemoryRouter>,
    )
    await waitFor(() =>
      expect(listRuns).toHaveBeenCalledWith(
        expect.objectContaining({ minRows: undefined, minSeconds: undefined }),
      ),
    )
  })

  it('offsets the request when paging forward', async () => {
    const listRuns = stub(25, [run()])
    render(<Runs />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())

    fireEvent.click(screen.getByText('Next'))
    await waitFor(() => expect(listRuns).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 10 })))
  })

  function chooseOption(label: string, option: string) {
    fireEvent.click(screen.getByLabelText(label))
    const choice = [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
      (o) => o.querySelector('.select-label')?.textContent === option,
    )
    fireEvent.click(choice as HTMLElement)
  }

  it('goes back to the first page on a new filter, and clears the filters from an empty result', async () => {
    const listRuns = stub(25, [run()])
    render(<Runs />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    fireEvent.click(screen.getByText('Next'))
    await waitFor(() => expect(listRuns).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 10 })))

    listRuns.mockResolvedValue({ items: [], total: 0 })
    chooseOption('Filter by status', 'Failed')
    await waitFor(() =>
      expect(listRuns).toHaveBeenLastCalledWith(
        expect.objectContaining({ status: ['FAILED', 'CONFIG_ERROR'], offset: 0 }),
      ),
    )
    fireEvent.click(await screen.findByRole('button', { name: 'Clear filters' }))
    await waitFor(() => expect(listRuns.mock.lastCall?.[0]?.status).toBeFalsy())
  })

  it('goes back to the first page when the page size changes', async () => {
    const listRuns = stub(60, [run()])
    render(<Runs />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    fireEvent.click(screen.getByText('Next'))
    await waitFor(() => expect(listRuns).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 10 })))
    chooseOption('Rows per page', '25')
    await waitFor(() =>
      expect(listRuns).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 0, limit: 25 })),
    )
  })

  it('surfaces a load failure', async () => {
    vi.spyOn(api, 'listRuns').mockRejectedValue(new Error('gateway timeout'))
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Runs />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText(/gateway timeout/)).toBeInTheDocument())
  })

  it('ignores a slow response for a page the user has already left', async () => {
    // M-22: page 2 resolving after page 3 replaced page 3's rows while the pager said 3.
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    let releasePage2: (v: { items: Run[]; total: number }) => void = () => {}
    vi.spyOn(api, 'listRuns').mockImplementation((p) => {
      const page = (p?.offset ?? 0) / 10 + 1
      if (page === 2) return new Promise((resolve) => (releasePage2 = resolve))
      return Promise.resolve({ items: [run({ id: `r${page}`, records_extracted: page * 100 })], total: 100 })
    })
    render(<Runs />, { wrapper: MemoryRouter })
    await screen.findByText('100')
    fireEvent.click(screen.getByText('Next'))
    fireEvent.click(screen.getByText('Next'))
    await screen.findByText('300')
    await act(async () => releasePage2({ items: [run({ id: 'r2', records_extracted: 200 })], total: 100 }))
    expect(screen.getByText('300')).toBeInTheDocument()
    expect(screen.queryByText('200')).toBeNull()
  })
})

describe('Runs empty state', () => {
  it("still says loading while the runs are out, though the filter's pipelines failed", async () => {
    // #282: the table took the page's combined error, so another request's failure hid its
    // "Loading…" and left bare headers.
    vi.spyOn(api, 'listRuns').mockReturnValue(new Promise<never>(() => {}))
    vi.spyOn(api, 'listPipelines').mockRejectedValue(new Error('boom'))
    render(<Runs />, { wrapper: MemoryRouter })
    expect(await screen.findByText(/boom/)).toBeInTheDocument()
    expect(screen.getByText('Loading…')).toBeInTheDocument()
  })

  it('takes its filters and page from the address, and writes a change back to it', async () => {
    // #285: held in state, they were gone on Back and could not be bookmarked or sent.
    const listRuns = stub(40)
    let search = ''
    const Where = () => {
      search = useLocation().search
      return null
    }
    render(
      <MemoryRouter initialEntries={['/runs?status=failed&pipeline=p1&page=2&size=25']}>
        <Runs />
        <Where />
      </MemoryRouter>,
    )
    await waitFor(() =>
      expect(listRuns).toHaveBeenLastCalledWith({
        limit: 25,
        offset: 25,
        status: ['FAILED', 'CONFIG_ERROR'],
        pipeline_id: 'p1',
      }),
    )

    fireEvent.click(await screen.findByRole('combobox', { name: 'Filter by status' }))
    fireEvent.click(await screen.findByRole('option', { name: 'All statuses' }))
    await waitFor(() =>
      expect(listRuns).toHaveBeenLastCalledWith({
        limit: 25,
        offset: 0,
        status: undefined,
        pipeline_id: 'p1',
      }),
    )
    expect(search).toBe('?pipeline=p1&size=25')
  })

  it('says loading, not empty, before the runs arrive', () => {
    vi.spyOn(api, 'listRuns').mockReturnValue(new Promise<never>(() => {}))
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Runs />, { wrapper: MemoryRouter })
    expect(screen.getByText('Loading…')).toBeInTheDocument()
    expect(screen.queryByText('No runs yet')).toBeNull()
  })

  it('does not claim there are no runs when the load failed', async () => {
    vi.spyOn(api, 'listRuns').mockRejectedValue(new Error('gateway timeout'))
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    render(<Runs />, { wrapper: MemoryRouter })
    await waitFor(() => expect(screen.getByText(/gateway timeout/)).toBeInTheDocument())
    expect(screen.queryByText('No runs yet')).toBeNull()
  })
})

describe('Runs page follows a run in flight', () => {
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

  it('refreshes the table while a run is in flight, and stops once it finishes', async () => {
    const list = vi
      .spyOn(api, 'listRuns')
      .mockResolvedValueOnce({ items: [run({ status: 'STAGED', completed_at: null })], total: 1 })
      .mockResolvedValue({ items: [run({ status: 'SUCCEEDED' })], total: 1 })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([{ id: 'p1', name: 'Demo' } as Pipeline])
    render(<Runs />, { wrapper: MemoryRouter })
    await waitFor(() =>
      expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuetext', 'Staged, step 4 of 5'),
    )

    await tick(3000)
    await waitFor(() => expect(screen.queryByRole('progressbar')).toBeNull())
    expect(list).toHaveBeenCalledTimes(2)

    await tick(15000)
    expect(list).toHaveBeenCalledTimes(2)
  })
})
