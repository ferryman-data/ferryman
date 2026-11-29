import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api, ApiError, type DataFlow as Flow, type FlowPipeline } from '../api/client'
import { expectCardLabels } from '../test/cards'
import { signInAs } from '../test/signIn'
import DataFlow from './DataFlow'

beforeEach(() => signInAs('ADMIN'))
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

const pipe = (over: Partial<FlowPipeline> & { id: string }): FlowPipeline => ({
  name: over.id,
  status: 'ACTIVE',
  last_run: { id: 'r', status: 'SUCCEEDED', queued_at: null, completed_at: null },
  source_connection_id: 'src',
  source_connection_name: 'Sales DB',
  source_connector: 'postgres',
  destination_connection_id: 'wh',
  destination_connection_name: 'Warehouse',
  destination_connector: 'postgres',
  reads_from: { namespace: 'sales', table: over.id, separator: '.' },
  writes_to: { namespace: 'dst', table: over.id, separator: '.' },
  succeeded_runs: 2,
  rows: 1500,
  ...over,
})

const flow = (over: Partial<Flow> = {}): Flow => ({
  window: '24h',
  since: '2026-11-08T10:00:00Z',
  history_from: null,
  pipelines: [
    pipe({ id: 'orders' }),
    pipe({
      id: 'refunds',
      rows: 20,
      last_run: { id: 'r', status: 'FAILED', queued_at: null, completed_at: null },
    }),
    pipe({
      id: 'files',
      rows: 0,
      status: 'PAUSED',
      source_connection_id: 'lake',
      source_connection_name: 'Lake',
      reads_from: { namespace: 'raw', table: 'files', separator: '/' },
    }),
  ],
  ...over,
})

function open(path = '/flow', answer: Flow | Error = flow()) {
  const call = vi.spyOn(api, 'dataFlow')
  if (answer instanceof Error) call.mockRejectedValue(answer)
  else call.mockResolvedValue(answer)
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/flow" element={<DataFlow />} />
      </Routes>
    </MemoryRouter>,
  )
  return call
}

const table = () => within(screen.getByRole('table'))
const names = () =>
  table()
    .getAllByRole('row')
    .slice(1)
    .map((r) => within(r).getAllByRole('cell')[0].textContent)

describe('DataFlow', () => {
  it('lists every pipeline in the table view, busiest first, with its route, status in words and rows', async () => {
    const call = open('/flow?view=table')
    await waitFor(() => expect(names()).toEqual(['orders', 'refunds', 'files']))
    expect(call).toHaveBeenCalledWith('24h')
    const files = table().getAllByRole('row')[3]
    expect(within(files).getByText('Lake · raw/files')).toBeInTheDocument()
    expect(within(files).getByText('Paused')).toBeInTheDocument()
    expect(within(table().getAllByRole('row')[2]).getByText('Failed')).toBeInTheDocument()
    expect(within(table().getAllByRole('row')[1]).getByText('1,500')).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 2, name: 'All connections' })).toBeInTheDocument()
    expect(screen.queryByRole('list', { name: 'Read from' })).toBeNull()
    expectCardLabels(screen.getByRole('table') as HTMLTableElement)
  })

  it('draws the diagram by default, with no table, and switches between them by View', async () => {
    open()
    expect(
      within(await screen.findByRole('list', { name: 'Read from' })).getAllByRole('button'),
    ).toHaveLength(2)
    expect(screen.queryByRole('table')).toBeNull()
    expect(screen.getByText('Last run failed')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('radio', { name: 'Table' }))
    await waitFor(() => expect(names()).toHaveLength(3))
    expect(screen.queryByRole('list', { name: 'Read from' })).toBeNull()
    expect(screen.queryByText('Last run failed')).toBeNull()
    fireEvent.click(screen.getByRole('radio', { name: 'Diagram' }))
    expect(await screen.findByRole('list', { name: 'Read from' })).toBeInTheDocument()
  })

  it('counts what it shows over the card: pipelines, rows read, failing and connections', async () => {
    open()
    await screen.findByRole('list', { name: 'Read from' })
    const cell = (k: string) => screen.getByText(k, { selector: '.k' }).closest('.cell') as HTMLElement
    expect(cell('Pipelines in the window')).toHaveTextContent('3')
    expect(cell('Pipelines in the window')).toHaveTextContent('2 sources into 1 destination')
    expect(cell('Rows read')).toHaveTextContent('1,520')
    expect(cell('Failing')).toHaveTextContent('1refunds')
    expect(cell('Connections')).toHaveTextContent('3')
    expect(screen.getByText(/3 pipelines · 1,520 rows read in the last 24 hours/)).toBeInTheDocument()
  })

  it('asks for the window chosen, and says it in the help line', async () => {
    const call = open()
    await screen.findByRole('list', { name: 'Read from' })
    expect(screen.getByRole('radiogroup', { name: 'Window' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('radio', { name: '7 days' }))
    await waitFor(() => expect(call).toHaveBeenLastCalledWith('7d'))
    expect(screen.getByText(/Rows are those successful runs read in the last 7 days;/)).toBeInTheDocument()
  })

  it('reads the flow again from Refresh', async () => {
    const call = open()
    await screen.findByRole('list', { name: 'Read from' })
    const before = call.mock.calls.length
    fireEvent.click(screen.getByRole('button', { name: 'Refresh the data flow' }))
    await waitFor(() => expect(call.mock.calls.length).toBe(before + 1))
  })

  it("never shows one window's rows under another's name, even when the new one fails", async () => {
    const call = open('/flow?view=table')
    await waitFor(() => expect(names()).toHaveLength(3))
    call.mockRejectedValue(new ApiError(500, 'boom'))
    fireEvent.click(screen.getByRole('radio', { name: '7 days' }))
    expect(await screen.findByText(/boom/)).toBeInTheDocument()
    expect(screen.queryByText('1,500')).toBeNull()
    expect(screen.queryByRole('list', { name: 'Read from' })).toBeNull()
  })

  it("shows a chosen connection's pipelines, and goes back to every connection", async () => {
    open('/flow?connection=lake')
    expect(await screen.findByRole('list', { name: 'Pipelines' })).toHaveTextContent('files')
    expect(screen.getByRole('heading', { level: 2, name: 'Lake: tables and pipelines' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('radio', { name: 'Table' }))
    await waitFor(() => expect(names()).toEqual(['files']))
    fireEvent.click(screen.getByRole('button', { name: 'All connections' }))
    await waitFor(() => expect(names()).toHaveLength(3))
    // The button pressed is gone: focus goes to the heading naming what the card now shows.
    await waitFor(() =>
      expect(screen.getByRole('heading', { level: 2, name: 'All connections' })).toHaveFocus(),
    )
  })

  it('shows every connection for one no pipeline uses', async () => {
    open('/flow?connection=gone&view=table')
    await waitFor(() => expect(names()).toHaveLength(3))
    expect(screen.queryByRole('button', { name: 'All connections' })).toBeNull()
  })

  it('says when the run history kept starts inside the window, and what that may leave out', async () => {
    open('/flow', flow({ history_from: '2026-11-08T15:00:00Z' }))
    expect(
      await screen.findByText(
        /Run history starts .*, besides each pipeline's latest run: rows moved before then may be missing\./,
      ),
    ).toBeInTheDocument()
  })

  it('says there are no pipelines yet only after an empty answer, in the table whatever the View', async () => {
    open('/flow', flow({ pipelines: [] }))
    expect(await screen.findByText('No pipelines yet')).toBeInTheDocument()
    expect(document.querySelector('.lineage')).toBeNull()
  })

  it('shows the table while loading, and the diagram once it can', async () => {
    let answer: (f: Flow) => void = () => {}
    vi.spyOn(api, 'dataFlow').mockReturnValue(new Promise<Flow>((resolve) => (answer = resolve)))
    render(
      <MemoryRouter initialEntries={['/flow']}>
        <Routes>
          <Route path="/flow" element={<DataFlow />} />
        </Routes>
      </MemoryRouter>,
    )
    // The table's rows and the four metric cards each carry their own words.
    expect(screen.getAllByText('Loading…').length).toBeGreaterThan(0)
    expect(document.querySelectorAll('.metric-cards .cell.busy')).toHaveLength(4)
    await act(async () => answer(flow()))
    expect(document.querySelectorAll('.metric-cards .cell.busy')).toHaveLength(0)
    expect(screen.getByRole('list', { name: 'Read from' })).toBeInTheDocument()
    expect(screen.queryByRole('table')).toBeNull()
  })

  it('shows a failed load, with no empty row', async () => {
    open('/flow', new ApiError(500, 'boom'))
    expect(await screen.findByText(/boom/)).toBeInTheDocument()
    expect(screen.queryByText('No pipelines yet')).toBeNull()
    expect(screen.queryByText('Loading…')).toBeNull()
  })

  it('shows the table instead of the diagram on a phone, and offers no View', async () => {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query === '(width <= 640px)',
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
    }))
    open()
    await waitFor(() => expect(names()).toHaveLength(3))
    expect(document.querySelector('.lineage')).toBeNull()
    expect(screen.queryByRole('radiogroup', { name: 'View' })).toBeNull()
  })

  it('on a phone explains no lines or cards, and narrows the table to a connection from a list', async () => {
    // #313: the legend and "focus a card" described a diagram that wasn't there, and nothing on
    // a phone could reach a connection's view.
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query === '(width <= 640px)',
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
    }))
    open()
    await waitFor(() => expect(names()).toEqual(['orders', 'refunds', 'files']))
    expect(screen.queryByText('Last run failed')).toBeNull()
    expect(screen.queryByText(/follow its lines/)).toBeNull()
    expect(screen.queryByText(/choose a connection/)).toBeNull()

    fireEvent.click(screen.getByRole('combobox', { name: 'Connection' }))
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual([
      'All connections',
      'Lake',
      'Sales DB',
      'Warehouse',
    ])
    fireEvent.click(screen.getByRole('option', { name: 'Lake' }))
    await waitFor(() => expect(names()).toEqual(['files']))
    expect(screen.getByRole('heading', { level: 2, name: 'Lake: tables and pipelines' })).toBeInTheDocument()
  })

  it('offers no list of connections where the diagram shows, and says what the keyboard can focus', async () => {
    open('/flow?connection=src')
    expect(
      await screen.findByText(/Point at a card, or focus a pipeline, to follow its lines/),
    ).toBeInTheDocument()
    expect(screen.queryByRole('combobox', { name: 'Connection' })).toBeNull()
    expect(screen.getByText('Last run failed')).toBeInTheDocument()
  })

  it('keeps the View chosen through a change of window', async () => {
    // #313: the table opened to read numbers closed again when a new window finished loading.
    const call = open('/flow?view=table')
    await waitFor(() => expect(names()).toHaveLength(3))
    call.mockResolvedValue(flow({ window: '7d' }))
    fireEvent.click(screen.getByRole('radio', { name: '7 days' }))
    await waitFor(() => expect(call).toHaveBeenLastCalledWith('7d'))
    await waitFor(() => expect(names()).toHaveLength(3))
    expect(screen.getByRole('radio', { name: 'Table' })).toBeChecked()
  })
})

describe('DataFlow follows a run in flight', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
  })
  afterEach(() => {
    vi.useRealTimers()
  })
  const tick = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms)
    })
  const running = { id: 'r', status: 'RUNNING', queued_at: null, completed_at: null }

  it('asks again while a pipeline shown is running, and stops once none is', async () => {
    const call = vi
      .spyOn(api, 'dataFlow')
      .mockResolvedValueOnce(flow({ pipelines: [pipe({ id: 'orders', rows: 0, last_run: running })] }))
      .mockResolvedValue(flow({ pipelines: [pipe({ id: 'orders', rows: 1500 })] }))
    render(
      <MemoryRouter initialEntries={['/flow?view=table']}>
        <Routes>
          <Route path="/flow" element={<DataFlow />} />
        </Routes>
      </MemoryRouter>,
    )
    await waitFor(() => expect(within(screen.getByRole('table')).getByText('Running')).toBeInTheDocument())
    await tick(3000)
    await waitFor(() => expect(within(screen.getByRole('table')).getByText('Succeeded')).toBeInTheDocument())
    expect(within(screen.getByRole('table')).getByText('1,500')).toBeInTheDocument()
    const calls = call.mock.calls.length
    await tick(9000)
    expect(call).toHaveBeenCalledTimes(calls)
  })
})
