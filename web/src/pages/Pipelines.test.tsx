import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { signInAs } from '../test/signIn'
import { expectCardLabels } from '../test/cards'
import { MemoryRouter, useLocation } from 'react-router-dom'
import Pipelines from './Pipelines'
import { api, type Pipeline } from '../api/client'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())
beforeEach(() => {
  signInAs('ADMIN')
})

const navigate = vi.fn()
vi.mock('react-router-dom', async (orig) => {
  const actual = await orig<typeof import('react-router-dom')>()
  return { ...actual, useNavigate: () => navigate }
})

function pipeline(over: Partial<Pipeline> = {}): Pipeline {
  return {
    id: 'p1',
    name: 'Demo',
    description: null,
    source_connection_id: 's1',
    destination_connection_id: 'd1',
    stream: 'orders',
    writes_to: { namespace: 'warehouse', table: 'orders_copy' },
    read_strategy: 'FULL_LOAD',
    write_mode: 'MERGE',
    delete_strategy: 'IGNORE',
    primary_key_columns: ['id'],
    read_config: null,
    schedule_type: 'FIXED_INTERVAL',
    schedule_config: { interval_seconds: 900 },
    status: 'ACTIVE',
    ...over,
  } as Pipeline
}

const renderPage = () =>
  render(
    <MemoryRouter>
      <ToastProvider>
        <Pipelines />
      </ToastProvider>
    </MemoryRouter>,
  )

describe('Pipelines page', () => {
  it('lists pipelines with their configuration', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    expect(screen.getByText('orders')).toBeInTheDocument()
    expect(screen.getByText('Full load')).toBeInTheDocument()
    // Active is the normal state and goes unsaid; anything else is shown beside the name.
    expect(screen.queryByText('Active')).toBeNull()
  })

  it("puts the source's connector icon to the left of the pipeline's name", async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline({ source_connector: 'azureblob' })])
    renderPage()
    const link = await screen.findByRole('link', { name: 'Demo' })
    const icon = link.closest('.name-cell')!.querySelector('.icon-slot > svg')
    expect(icon).toHaveClass('connector-icon')
    expect(icon).toHaveAttribute('data-connector', 'azureblob')
  })

  it('shows a file-based pipeline as a page with its file format, in the same slot as the others', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([
      pipeline({
        id: 'p1',
        name: 'Events',
        source_connector: 'azureblob',
        read_config: { options: { file_format: 'json', json_columns: 'payload' } },
      }),
      pipeline({ id: 'p2', name: 'Orders', source_connector: 'postgres' }),
    ])
    renderPage()
    const file = await screen.findByRole('img', { name: 'JSON files' })
    expect(file).toHaveTextContent('JSON')
    expect(file.parentElement).toHaveClass('icon-slot')
    const db = screen
      .getByRole('link', { name: 'Orders' })
      .closest('.name-cell')!
      .querySelector('.icon-slot svg')
    expect(db).toHaveAttribute('data-kind', 'database')
  })

  it('marks a pipeline the user can see but not change or run, and offers no action on it', async () => {
    // #525: a connection of it is restricted to teams the user is not in.
    vi.spyOn(api, 'listPipelines').mockResolvedValue([
      pipeline({ usable: false }),
      pipeline({ id: 'p2', name: 'Theirs', usable: true }),
    ])
    renderPage()
    const row = (await screen.findByRole('link', { name: 'Demo' })).closest('tr')!
    expect(within(row).getByText('Restricted')).toBeVisible()
    expect(within(row).queryAllByRole('button')).toEqual([])
    const open = screen.getByRole('link', { name: 'Theirs' }).closest('tr')!
    expect(within(open).queryByText('Restricted')).toBeNull()
    expect(within(open).getAllByRole('button').length).toBeGreaterThan(0)
    expect(screen.getByText(/^Restricted: a connection of it is for teams you are not in/)).toBeVisible()
  })

  it('shows a paused pipeline as paused beside its name', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline({ status: 'PAUSED' })])
    renderPage()
    const tag = await screen.findByText('Paused')
    expect(tag).toHaveClass('pill', 'paused')
    expect(tag.closest('td')).toHaveTextContent('Demo')
  })

  it('shows a pipeline its connection holds as paused, naming the connection', async () => {
    // Its own status is ACTIVE: nothing runs for it all the same (#484).
    vi.spyOn(api, 'listPipelines').mockResolvedValue([
      pipeline({ held_by: { connection_id: 'c1', connection_name: 'Orders DB', state: 'PAUSED' } }),
    ])
    renderPage()
    const tag = await screen.findByText('Paused')
    expect(tag).toHaveClass('pill', 'paused')
    expect(tag.closest('td')).toHaveTextContent('Demo')
    expect(tag.closest('td')).toHaveTextContent('by Orders DB')
  })

  it('shows one held by a disabled connection as disabled', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([
      pipeline({ held_by: { connection_id: 'c1', connection_name: 'Orders DB', state: 'DISABLED' } }),
    ])
    renderPage()
    expect(await screen.findByText('Disabled')).toHaveClass('pill', 'disabled')
  })

  it('says a pipeline’s own status, not its connection’s, when both are set', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([
      pipeline({
        status: 'DISABLED',
        held_by: { connection_id: 'c1', connection_name: 'Orders DB', state: 'PAUSED' },
      }),
    ])
    renderPage()
    const tag = await screen.findByText('Disabled')
    expect(tag.closest('td')).not.toHaveTextContent('by Orders DB')
    expect(screen.queryByText('Paused')).toBeNull()
  })

  // UX-11: the list had no last run and showed the schedule enum, so nobody could see from it
  // which pipelines were failing.
  it("shows each pipeline's last run and its schedule as a cadence", async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([
      pipeline({
        last_run: {
          id: 'r1',
          status: 'FAILED',
          queued_at: new Date(Date.now() - 5 * 60_000).toISOString(),
          completed_at: null,
        },
      }),
      pipeline({ id: 'p2', name: 'Fresh', schedule_type: 'MANUAL', schedule_config: null, last_run: null }),
    ])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    expect(screen.getByText('Last run')).toBeInTheDocument()
    expect(screen.getByText('Failed')).toHaveClass('pill', 'fail')
    expect(screen.getByText('5m ago')).toBeInTheDocument()
    expect(screen.getByText('Never')).toBeInTheDocument()
    expect(screen.getByText('every 15m')).toBeInTheDocument()
    expect(screen.getByText('Manual')).toBeInTheDocument()
    expect(screen.queryByText('FIXED_INTERVAL')).toBeNull()
  })

  it('scrolls the table inside its own wrapper and marks the columns narrower screens drop', async () => {
    // UX-17: without a wrapper a wide table scrolled the whole content pane sideways at 375px.
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    expect(document.querySelector('table.grid')?.parentElement).toHaveClass('table-scroll')
    const optional = [...document.querySelectorAll('th.opt-col')].map((t) => t.textContent)
    expect(optional).toEqual(['Route', 'Schedule'])
    expect(document.querySelectorAll('td.opt-col')).toHaveLength(2)
    const wide = [...document.querySelectorAll('th.wide-col')].map((t) => t.textContent)
    expect(wide).toEqual(['Read', 'Write'])
  })

  it('names each cell after its column, for the stacked cards a phone shows', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    expectCardLabels(document.querySelector('table.grid')!)
  })

  it('shows where a pipeline reads and writes in one capped route cell', async () => {
    // A 63-character stream name in a column of its own grew it to 545px and pushed the
    // row's actions off-screen; each end is now capped, with the whole route shown on hover
    // when an end is cut.
    vi.spyOn(api, 'listPipelines').mockResolvedValue([
      pipeline({
        reads_from: { namespace: 'src', table: 'orders' },
        writes_to: { namespace: 'dst', table: 'orders_copy' },
      }),
    ])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    const route = document.querySelector<HTMLElement>('.route-cell')!
    expect(route.querySelectorAll('.cap')).toHaveLength(2)
    expect(route).toHaveTextContent('src.ordersdst.orders_copy')
    expect(route).not.toHaveAttribute('title')
    const end = route.querySelectorAll<HTMLElement>('.cap')[1]
    Object.defineProperty(end, 'scrollWidth', { configurable: true, value: 200 })
    Object.defineProperty(end, 'clientWidth', { configurable: true, value: 80 })
    fireEvent.mouseEnter(route)
    expect(document.body.querySelector('.tip-bubble')).toHaveTextContent('src.orders → dst.orders_copy')
  })

  it('filters by how a pipeline stands and by a connection it uses, from the address too', async () => {
    // #290: "which are failing", "which are paused" and "which use this connection" could not
    // be asked; #287's count on the connections list links here with ?connection=, which means
    // either end and has no picker: a line over the table says it and takes it off.
    const run = (status: string) => ({ id: 'r', status, queued_at: null, completed_at: null })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([
      pipeline({ id: 'a', name: 'failing-one', last_run: run('FAILED') }),
      pipeline({ id: 'b', name: 'running-one', last_run: run('RUNNING') }),
      pipeline({ id: 'c', name: 'paused-one', status: 'PAUSED', last_run: run('FAILED') }),
      pipeline({
        id: 'd',
        name: 'other-conn',
        source_connection_id: 's2',
        source_connection_name: 'Lake',
        last_run: run('SUCCEEDED'),
      }),
    ])
    const names = () =>
      screen
        .getAllByRole('row')
        .slice(1)
        .map((r) => r.querySelector('a.link')?.textContent)
    render(
      <MemoryRouter initialEntries={['/pipelines?connection=s2']}>
        <ToastProvider>
          <Pipelines />
        </ToastProvider>
      </MemoryRouter>,
    )
    await waitFor(() => expect(names()).toEqual(['other-conn']))

    const pick = async (filter: string, option: string) => {
      fireEvent.click(screen.getByRole('combobox', { name: filter }))
      fireEvent.click(await screen.findByRole('option', { name: option }))
    }
    expect(screen.getByText(/Only the pipelines that read from or write to Lake\./)).toBeInTheDocument()
    expect(screen.queryByRole('combobox', { name: 'Filter by connection' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Show every pipeline' }))
    await waitFor(() => expect(names()).toHaveLength(4))
    await pick('Filter by status', 'Failing')
    // Paused says so before its last run: it is not "failing".
    await waitFor(() => expect(names()).toEqual(['failing-one']))
    await pick('Filter by status', 'Running')
    await waitFor(() => expect(names()).toEqual(['running-one']))
    await pick('Filter by status', 'Paused')
    await waitFor(() => expect(names()).toEqual(['paused-one']))

    await pick('Filter by source', 'Lake')
    expect(await screen.findByText('No pipelines match these filters')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }))
    await waitFor(() => expect(names()).toHaveLength(4))
  })

  it('filters a pipeline its connection holds as the status its row shows', async () => {
    const heldBy = (state: 'PAUSED' | 'DISABLED') => ({
      connection_id: 'c1',
      connection_name: 'Orders DB',
      state,
    })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([
      pipeline({ id: 'a', name: 'held', held_by: heldBy('PAUSED') }),
      pipeline({ id: 'b', name: 'stopped', held_by: heldBy('DISABLED') }),
      pipeline({ id: 'c', name: 'going' }),
    ])
    render(
      <MemoryRouter initialEntries={['/pipelines?status=paused']}>
        <ToastProvider>
          <Pipelines />
        </ToastProvider>
      </MemoryRouter>,
    )
    expect(await screen.findByText('held')).toBeInTheDocument()
    expect(screen.queryByText('stopped')).toBeNull()
    expect(screen.queryByText('going')).toBeNull()
  })

  it('filters by source and by destination, together, each offering only its own side', async () => {
    // #639: one Connection filter matched either end, so "from the shop into the lake" could
    // not be asked.
    const route = (id: string, source: string, destination: string) =>
      pipeline({
        id,
        name: id,
        source_connection_id: source,
        source_connection_name: source,
        destination_connection_id: destination,
        destination_connection_name: destination,
      })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([
      route('shop-to-warehouse', 'Shop', 'Warehouse'),
      route('shop-to-lake', 'Shop', 'Lake'),
      route('crm-to-lake', 'CRM', 'Lake'),
      // A connection that is both: it is a source here and a destination above.
      route('lake-to-warehouse', 'Lake', 'Warehouse'),
    ])
    const names = () =>
      screen
        .getAllByRole('row')
        .slice(1)
        .map((r) => r.querySelector('a.link')?.textContent)
    let search = ''
    const Where = () => {
      search = useLocation().search
      return null
    }
    render(
      <MemoryRouter initialEntries={['/pipelines?destination=Lake']}>
        <ToastProvider>
          <Pipelines />
          <Where />
        </ToastProvider>
      </MemoryRouter>,
    )
    await waitFor(() => expect(names()).toEqual(['shop-to-lake', 'crm-to-lake']))

    fireEvent.click(screen.getByRole('combobox', { name: 'Filter by source' }))
    expect((await screen.findAllByRole('option')).map((o) => o.textContent)).toEqual([
      'All sources',
      'CRM',
      'Lake',
      'Shop',
    ])
    fireEvent.click(screen.getByRole('option', { name: 'Shop' }))
    await waitFor(() => expect(names()).toEqual(['shop-to-lake']))
    expect(search).toBe('?destination=Lake&source=Shop')

    fireEvent.click(screen.getByRole('combobox', { name: 'Filter by destination' }))
    expect((await screen.findAllByRole('option')).map((o) => o.textContent)).toEqual([
      'All destinations',
      'Lake',
      'Warehouse',
    ])
    fireEvent.click(screen.getByRole('option', { name: 'All destinations' }))
    await waitFor(() => expect(names()).toEqual(['shop-to-warehouse', 'shop-to-lake']))
  })

  it('sorts by a column from its heading, says the order, and keeps it in the address', async () => {
    // #290: the list could not be sorted by last run, or at all.
    const run = (queued_at: string) => ({ id: 'r', status: 'SUCCEEDED', queued_at, completed_at: null })
    vi.spyOn(api, 'listPipelines').mockResolvedValue([
      pipeline({ id: 'b', name: 'beta', last_run: run('2026-11-10T10:00:00Z') }),
      pipeline({ id: 'n', name: 'never' }),
      pipeline({ id: 'a', name: 'Alpha', last_run: run('2026-11-12T10:00:00Z') }),
    ])
    let search = ''
    const Where = () => {
      search = useLocation().search
      return null
    }
    render(
      <MemoryRouter initialEntries={['/pipelines']}>
        <ToastProvider>
          <Pipelines />
          <Where />
        </ToastProvider>
      </MemoryRouter>,
    )
    const names = () =>
      screen
        .getAllByRole('row')
        .slice(1)
        .map((r) => r.querySelector('a.link')?.textContent)
    // Unsorted is the order the server gave.
    await waitFor(() => expect(names()).toEqual(['beta', 'never', 'Alpha']))
    const lastRun = screen.getByRole('columnheader', { name: 'Last run' })
    expect(lastRun).not.toHaveAttribute('aria-sort')

    // Newest first on the first press; a pipeline that never ran is last either way.
    fireEvent.click(within(lastRun).getByRole('button', { name: 'Last run' }))
    expect(names()).toEqual(['Alpha', 'beta', 'never'])
    expect(lastRun).toHaveAttribute('aria-sort', 'descending')
    expect(search).toBe('?sort=last_run&dir=desc')
    fireEvent.click(within(lastRun).getByRole('button', { name: 'Last run' }))
    expect(names()).toEqual(['beta', 'Alpha', 'never'])
    expect(lastRun).toHaveAttribute('aria-sort', 'ascending')
    // A third press puts the server's order back.
    fireEvent.click(within(lastRun).getByRole('button', { name: 'Last run' }))
    expect(names()).toEqual(['beta', 'never', 'Alpha'])
    expect(search).toBe('')

    // Names sort without regard to case, from A first.
    fireEvent.click(screen.getByRole('button', { name: 'Name' }))
    expect(names()).toEqual(['Alpha', 'beta', 'never'])
    expect(screen.getByRole('columnheader', { name: 'Name' })).toHaveAttribute('aria-sort', 'ascending')
    expect(lastRun).not.toHaveAttribute('aria-sort')
  })

  it.each(['__proto__', 'constructor', 'nonsense'])(
    'ignores ?status=%s, which the page never offered',
    async (status) => {
      // Review of #364: a key every object answers to was called as a filter, and the page crashed.
      vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
      render(
        <MemoryRouter initialEntries={[`/pipelines?status=${status}`]}>
          <ToastProvider>
            <Pipelines />
          </ToastProvider>
        </MemoryRouter>,
      )
      expect(await screen.findByRole('link', { name: 'Demo' })).toBeInTheDocument()
    },
  )

  it('sorts from a list wherever a sorting heading is hidden', async () => {
    // Review of #364: the headings were the only sort controls. A phone's cards hide them all,
    // and below 1600px the Read and Write columns are gone.
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query === '(width < 1600px)',
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
    }))
    vi.spyOn(api, 'listPipelines').mockResolvedValue([
      pipeline({ id: 'b', name: 'beta' }),
      pipeline({ id: 'a', name: 'alpha' }),
    ])
    render(
      <MemoryRouter initialEntries={['/pipelines?sort=name']}>
        <ToastProvider>
          <Pipelines />
        </ToastProvider>
      </MemoryRouter>,
    )
    const names = () =>
      screen
        .getAllByRole('row')
        .slice(1)
        .map((r) => r.querySelector('a.link')?.textContent)
    await waitFor(() => expect(names()).toEqual(['alpha', 'beta']))
    // A sort that came with the address shows as the list's choice, and can be changed or cleared.
    const sort = screen.getByRole('combobox', { name: 'Sort pipelines' })
    expect(sort).toHaveTextContent('Name, A to Z')
    fireEvent.click(sort)
    fireEvent.click(await screen.findByRole('option', { name: 'Name, Z to A' }))
    await waitFor(() => expect(names()).toEqual(['beta', 'alpha']))
    fireEvent.click(sort)
    fireEvent.click(await screen.findByRole('option', { name: 'As listed' }))
    await waitFor(() => expect(names()).toEqual(['beta', 'alpha']))
    vi.unstubAllGlobals()
  })

  it.each([
    ['read', 'desc', 'Read strategy, Z to A'],
    ['write', 'desc', 'Write mode, Z to A'],
    ['read', 'asc', 'Read strategy, A to Z'],
    ['last_run', 'asc', 'Last run, oldest first'],
  ])('names the order ?sort=%s&dir=%s in the list', async (key, dir, label) => {
    // Review of #364: a descending Read or Write order, which the headings give, had no entry.
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query === '(width < 1600px)',
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
    }))
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    render(
      <MemoryRouter initialEntries={[`/pipelines?sort=${key}${dir === 'desc' ? '&dir=desc' : ''}`]}>
        <ToastProvider>
          <Pipelines />
        </ToastProvider>
      </MemoryRouter>,
    )
    await screen.findByRole('link', { name: 'Demo' })
    expect(screen.getByRole('combobox', { name: 'Sort pipelines' })).toHaveTextContent(label)
    vi.unstubAllGlobals()
  })

  it('offers no sort list where the headings show', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()
    await screen.findByRole('link', { name: 'Demo' })
    expect(screen.queryByRole('combobox', { name: 'Sort pipelines' })).toBeNull()
  })

  it('filters the list by name', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([
      pipeline(),
      pipeline({ id: 'p2', name: 'Orders nightly' }),
    ])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    // A visible label, like the other filters, not only an accessible name.
    expect(screen.getByLabelText('Filter pipelines by name').closest('label')).toHaveTextContent('Name')
    fireEvent.change(screen.getByLabelText('Filter pipelines by name'), { target: { value: 'ORDERS' } })
    expect(screen.queryByText('Demo')).toBeNull()
    expect(screen.getByText('Orders nightly')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Filter pipelines by name'), { target: { value: 'zzz' } })
    expect(screen.getByText(/No pipelines match/)).toBeInTheDocument()
  })

  it('offers to clear a name filter that matches nothing', async () => {
    // #142: the filtered-to-nothing row had no way out, where Runs, the audit log and keys do.
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline({ id: 'p1', name: 'Demo' })])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    fireEvent.change(screen.getByLabelText('Filter pipelines by name'), { target: { value: 'zzz' } })
    fireEvent.click(screen.getByRole('button', { name: 'Clear filter' }))
    expect(screen.getByLabelText('Filter pipelines by name')).toHaveValue('')
    expect(screen.getByText('Demo')).toBeInTheDocument()
  })

  it('shows an empty state rather than a bare table', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    renderPage()
    await waitFor(() => expect(screen.getByText('No pipelines yet')).toBeInTheDocument())
  })

  it('surfaces a load failure instead of looking empty', async () => {
    vi.spyOn(api, 'listPipelines').mockRejectedValue(new Error('503 unavailable'))
    renderPage()
    await waitFor(() => expect(screen.getByText(/503 unavailable/)).toBeInTheDocument())
  })

  it('navigates to the detail page when the row is clicked', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())

    fireEvent.click(screen.getByText('orders'))
    expect(navigate).toHaveBeenCalledWith('/pipelines/p1')
  })

  it("lets the name link navigate by itself instead of also pushing the row's own navigation", async () => {
    // The click bubbled from the link to the row, which navigated again: two history entries
    // for one click (Back appeared to do nothing), and a ctrl/cmd-click that should open a
    // new tab also moved the current one.
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    navigate.mockClear()

    fireEvent.click(screen.getByText('Demo'))
    fireEvent.click(screen.getByText('Demo'), { ctrlKey: true })
    expect(navigate).not.toHaveBeenCalled()
  })

  it('does not navigate when an action button is clicked', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    navigate.mockClear()

    fireEvent.click(screen.getByLabelText('Pause schedule for Demo'))
    expect(navigate).not.toHaveBeenCalled()
  })

  it('clears a load error once a later reload succeeds', async () => {
    // `load` never reset the error, so a reload that failed left its banner up for good.
    vi.spyOn(api, 'pausePipeline').mockResolvedValue(pipeline() as never)
    const list = vi
      .spyOn(api, 'listPipelines')
      .mockResolvedValueOnce([pipeline()])
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValue([pipeline()])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('Pause schedule for Demo'))
    await waitFor(() => expect(screen.getByText(/Could not load pipelines/)).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('Pause schedule for Demo'))
    await waitFor(() => expect(list).toHaveBeenCalledTimes(3))
    await waitFor(() => expect(screen.queryByText(/Could not load pipelines/)).toBeNull())
  })

  it('renders a disabled pipeline with its own status', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline({ status: 'DISABLED' })])
    renderPage()
    await waitFor(() => expect(screen.getByText('Disabled')).toBeInTheDocument())
  })

  it('links to the wizard at its own URL', async () => {
    // UX-07: the wizard was state inside this page, so a reload threw it away.
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    expect(screen.getByText('New pipeline').closest('a')).toHaveAttribute('href', '/pipelines/new')
  })
})

describe('Pipelines with nothing to connect', () => {
  // An empty list offered New pipeline, whose wizard can't pass its first field without connections.
  it('says what a pipeline needs, offers the connection form, and blocks New pipeline with the reason', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    vi.spyOn(api, 'listConnections').mockResolvedValue([{ roles: ['source'] } as never])
    renderPage()
    expect(
      await screen.findByText(/A pipeline needs a source and a destination connection/),
    ).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'New connection' })).toHaveAttribute('href', '/connections/new')
    const create = screen.getByRole('link', { name: 'New pipeline' })
    expect(create).toHaveAttribute('aria-disabled', 'true')
    expect(create).toHaveAccessibleDescription('Add a source and a destination connection first')
  })

  it('offers the wizard as before once both ends exist, and never asks when the list has rows', async () => {
    const list = vi
      .spyOn(api, 'listConnections')
      .mockResolvedValue([{ roles: ['source'] }, { roles: ['destination'] }] as never)
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    const { unmount } = renderPage()
    await waitFor(() => expect(list).toHaveBeenCalledTimes(1))
    expect(await screen.findByText('Create one to start routing data.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'New pipeline' })).not.toHaveAttribute('aria-disabled')
    unmount()

    list.mockClear()
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()
    await screen.findByText('Demo')
    expect(list).not.toHaveBeenCalled()
  })
})

describe('Pipelines with nothing to connect, refreshed', () => {
  // The connections were asked for once: added elsewhere, they left New pipeline blocked until a reload.
  it('asks for the connections again on Refresh while the list is empty', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([])
    const list = vi.spyOn(api, 'listConnections').mockResolvedValue([{ roles: ['source'] } as never])
    renderPage()
    await screen.findByText(/A pipeline needs a source and a destination connection/)
    list.mockResolvedValue([{ roles: ['source'] }, { roles: ['destination'] }] as never)
    fireEvent.click(screen.getByRole('button', { name: 'Refresh pipelines' }))
    expect(await screen.findByText('Create one to start routing data.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'New pipeline' })).not.toHaveAttribute('aria-disabled')
  })
})

describe('Pipelines empty state', () => {
  // L-23: "No pipelines yet" showed while loading and beside a load error.
  it('says loading, not empty, before the list arrives', () => {
    vi.spyOn(api, 'listPipelines').mockReturnValue(new Promise<never>(() => {}))
    renderPage()
    expect(screen.getByText('Loading…')).toBeInTheDocument()
    expect(screen.queryByText('No pipelines yet')).toBeNull()
  })

  it('does not claim there are none when the load failed', async () => {
    vi.spyOn(api, 'listPipelines').mockRejectedValue(new Error('gateway timeout'))
    renderPage()
    await waitFor(() => expect(screen.getByText(/gateway timeout/)).toBeInTheDocument())
    expect(screen.queryByText('No pipelines yet')).toBeNull()
    expect(screen.queryByText('Loading…')).toBeNull()
  })
})

describe('Pipelines page follows a run in flight', () => {
  const inFlight = (status: string) =>
    pipeline({
      last_run: { id: 'r1', status, queued_at: new Date().toISOString(), completed_at: null },
    })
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

  it('shows the stage of a queued or running pipeline, and refreshes the row without a reload', async () => {
    const list = vi
      .spyOn(api, 'listPipelines')
      .mockResolvedValueOnce([inFlight('QUEUED')])
      .mockResolvedValueOnce([inFlight('RUNNING')])
      .mockResolvedValue([
        pipeline({
          last_run: {
            id: 'r1',
            status: 'SUCCEEDED',
            queued_at: new Date().toISOString(),
            completed_at: new Date().toISOString(),
          },
        }),
      ])
    renderPage()
    await waitFor(() => expect(screen.getByText('Queued')).toBeInTheDocument())
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuetext', 'Queued, step 1 of 5')

    await tick(3000)
    await waitFor(() => expect(screen.getByText('Running')).toBeInTheDocument())
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuetext', 'Running, step 3 of 5')

    await tick(3000)
    await waitFor(() => expect(screen.getByText('Succeeded')).toBeInTheDocument())
    expect(screen.queryByRole('progressbar')).toBeNull()

    const calls = list.mock.calls.length
    await tick(15000)
    expect(list.mock.calls.length).toBe(calls)
  })

  it('does not poll when nothing is in flight', async () => {
    const list = vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()
    await waitFor(() => expect(screen.getByText('Demo')).toBeInTheDocument())
    await tick(15000)
    expect(list).toHaveBeenCalledTimes(1)
  })
})

describe('Pipelines where it writes', () => {
  it('shows the schema and table each pipeline writes', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline()])
    renderPage()

    // The header is there from the first render; the row only once the list has loaded.
    expect(await screen.findByText('warehouse.orders_copy')).toBeInTheDocument()
    expect(screen.getByText('Route')).toBeInTheDocument()
  })

  it('says so when the server gave none', async () => {
    vi.spyOn(api, 'listPipelines').mockResolvedValue([pipeline({ writes_to: undefined })])
    renderPage()

    // Wait for the row: before the list loads there is nothing to find, which proves nothing.
    const row = (await screen.findByText('Demo')).closest('tr') as HTMLElement
    expect(row).toHaveTextContent('—')
    expect(screen.queryByText('warehouse.orders_copy')).toBeNull()
  })
})
