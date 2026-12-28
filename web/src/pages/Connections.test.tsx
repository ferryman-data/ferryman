import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { signInAs } from '../test/signIn'
import { MemoryRouter } from 'react-router-dom'
import Connections from './Connections'
import { api, ApiError, type Connection, type ConnectorCatalogEntry, type TestResult } from '../api/client'
import { expectCardLabels } from '../test/cards'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())
const catalog = [
  {
    name: 'postgres',
    display_name: 'PostgreSQL',
    role: 'source',
    namespace: { key: 'schema', label: 'Schema' },
  },
  {
    name: 'azuresql',
    display_name: 'SQL Server / Azure SQL',
    role: 'source',
    namespace: { key: 'schema', label: 'Schema' },
  },
  {
    name: 'azureblob',
    display_name: 'Azure Blob Storage',
    role: 'source',
    namespace: { key: 'container', label: 'Container' },
  },
] as ConnectorCatalogEntry[]

beforeEach(() => {
  signInAs('ADMIN')
  vi.spyOn(api, 'catalogConnectors').mockResolvedValue(catalog)
})

const navigate = vi.fn()
vi.mock('react-router-dom', async (orig) => {
  const actual = await orig<typeof import('react-router-dom')>()
  return { ...actual, useNavigate: () => navigate }
})

const pg: Connection = {
  id: 'c1',
  name: 'localhost',
  roles: ['source'],
  connector: 'postgres',
  database_key: 'c1',
  access_teams: null,
  cloud_credential: null,
  usable: true,
  config: { host: 'db', schema: 'src' },
  server: 'db',
  namespace: 'src',
  pipelines: [],
}
const azure: Connection = {
  id: 'c2',
  name: 'forecast',
  roles: ['source'],
  connector: 'azuresql',
  database_key: 'c2',
  access_teams: null,
  cloud_credential: null,
  usable: true,
  config: { server: 'sql.example.net', schema: 'dbo' },
  server: 'sql.example.net',
  namespace: 'dbo',
}
const blob: Connection = {
  id: 'c4',
  name: 'lake',
  roles: ['source'],
  connector: 'azureblob',
  database_key: 'c4',
  access_teams: null,
  cloud_credential: null,
  usable: true,
  config: { account: 'lakeacct', container: 'raw' },
  server: 'lakeacct',
  namespace: 'raw',
}

const renderPage = () =>
  render(
    <MemoryRouter>
      <ToastProvider>
        <Connections />
      </ToastProvider>
    </MemoryRouter>,
  )

describe('Connections page', () => {
  it('shows where each connection points, as the server reads it from its own settings', async () => {
    // #139: host or server and a schema were read for every connector, so Blob Storage's account
    // and container showed as dashes.
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg, azure, blob])
    renderPage()
    await waitFor(() => expect(screen.getByText('db')).toBeInTheDocument())
    expect(screen.getByText('sql.example.net')).toBeInTheDocument()
    expect(screen.getByText('lakeacct')).toBeInTheDocument()
    expect(screen.getByText('raw')).toBeInTheDocument()
  })

  it("heads the namespace column in each listed connector's own word", async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg, azure])
    const { unmount } = renderPage()
    expect(await screen.findByRole('columnheader', { name: 'Schema' })).toBeInTheDocument()
    unmount()

    vi.mocked(api.listConnections).mockResolvedValue([pg, blob])
    renderPage()
    expect(await screen.findByRole('columnheader', { name: 'Schema / Container' })).toBeInTheDocument()
  })

  it("names each connector by its product name, not the key it's stored under", async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg, azure, blob])
    renderPage()
    expect(await screen.findByText('PostgreSQL')).toBeInTheDocument()
    expect(screen.getByText('SQL Server / Azure SQL')).toBeInTheDocument()
    expect(screen.getByText('Azure Blob Storage')).toBeInTheDocument()
    expect(screen.queryByText('azureblob')).toBeNull()
  })

  it('tags each role a connection has', async () => {
    const both = { ...pg, id: 'c3', name: 'shared', roles: ['source', 'destination'] } satisfies Connection
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg, both])
    renderPage()
    const row = (await screen.findByRole('link', { name: 'shared' })).closest('tr')!
    const roles = within(row).getByText('Source').closest('td')!
    const tags = [...roles.querySelectorAll('.tag')]
    expect(tags.map((t) => t.textContent)).toEqual(['Source', 'Destination'])
    // Two equal roles, one neutral style: lime is for signal only.
    expect(tags.filter((t) => t.classList.contains('accent'))).toEqual([])
  })

  it("puts each connection's connector icon to the left of its name", async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg, azure])
    renderPage()
    const link = await screen.findByRole('link', { name: 'forecast' })
    const icon = link.previousElementSibling
    expect(icon).toHaveClass('connector-icon')
    expect(icon).toHaveAttribute('data-connector', 'azuresql')
    expect(screen.getByRole('link', { name: 'localhost' }).previousElementSibling).toHaveAttribute(
      'data-connector',
      'postgres',
    )
  })

  it('cuts a long name it does not link, as it cuts a linked one', async () => {
    // #139: the name wrapped where other lists cut it.
    signInAs('MEMBER')
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    renderPage()
    expect(await screen.findByText('localhost')).toHaveClass('name-text')
  })

  it('scrolls the table inside its own wrapper', async () => {
    // UX-17: without a wrapper a wide table scrolled the whole content pane sideways at 375px.
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    renderPage()
    await waitFor(() => expect(screen.getByText('db')).toBeInTheDocument())
    expect(document.querySelector('table.grid')?.parentElement).toHaveClass('table-scroll')
  })

  it('names each cell after its column, for the stacked cards a phone shows', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    renderPage()
    await waitFor(() => expect(screen.getByText('db')).toBeInTheDocument())
    expectCardLabels(document.querySelector('table.grid')!)
  })

  it('falls back to a dash when the connection sets neither', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([
      { ...pg, config: {}, server: null, namespace: null, access_teams: null, usable: true },
    ])
    renderPage()
    await waitFor(() => expect(screen.getAllByText('—').length).toBe(2))
  })

  it('shows an empty state', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([])
    renderPage()
    await waitFor(() => expect(screen.getByText('No connections yet')).toBeInTheDocument())
  })

  it('shows a test of a connection as its checks, in a dialog named for it', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    const test = vi.spyOn(api, 'testConnection').mockResolvedValue({
      ok: true,
      error: null,
      checks: [
        { role: 'source', check: 'Connects', outcome: 'passed', detail: null, fix: null },
        { role: 'source', check: 'May use schema src', outcome: 'passed', detail: null, fix: null },
      ],
    })
    renderPage()
    await waitFor(() => expect(screen.getByText('localhost')).toBeInTheDocument())

    fireEvent.click(screen.getByLabelText('Test localhost'))

    const dialog = await screen.findByRole('dialog', { name: 'Test localhost' })
    expect(await within(dialog).findByText('May use schema src')).toBeInTheDocument()
    expect(within(dialog).getByRole('status')).toHaveTextContent('Every check passed.')
    expect(test).toHaveBeenCalledWith('c1')
    // Nothing to save: only a Close.
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('shows what failed in a test, with why and the fix', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    vi.spyOn(api, 'testConnection').mockResolvedValue({
      ok: false,
      error: 'May use schema src: app has no USAGE on schema src.',
      checks: [
        { role: 'source', check: 'Connects', outcome: 'passed', detail: null, fix: null },
        {
          role: 'source',
          check: 'May use schema src',
          outcome: 'failed',
          detail: 'app has no USAGE on schema src.',
          fix: 'GRANT USAGE ON SCHEMA "src" TO "app";',
        },
      ],
    })
    renderPage()
    await waitFor(() => expect(screen.getByText('localhost')).toBeInTheDocument())

    fireEvent.click(screen.getByLabelText('Test localhost'))

    const dialog = await screen.findByRole('dialog', { name: 'Test localhost' })
    expect(await within(dialog).findByText('app has no USAGE on schema src.')).toBeInTheDocument()
    expect(within(dialog).getByText('GRANT USAGE ON SCHEMA "src" TO "app";')).toBeInTheDocument()
  })

  it('says so in the dialog when the test could not be asked for', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    vi.spyOn(api, 'testConnection').mockRejectedValue(new Error('gateway timeout'))
    renderPage()
    await waitFor(() => expect(screen.getByText('localhost')).toBeInTheDocument())

    fireEvent.click(screen.getByLabelText('Test localhost'))

    expect(await within(await screen.findByRole('dialog')).findByRole('alert')).toHaveTextContent(
      'gateway timeout',
    )
  })

  it('says it is checking while a test is out', async () => {
    // The dialog, open over the list, is what says a test is running: the button had a spinner.
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    let release: (v: TestResult) => void = () => {}
    vi.spyOn(api, 'testConnection').mockImplementation(() => new Promise((r) => (release = r)))
    renderPage()
    await waitFor(() => expect(screen.getByText('localhost')).toBeInTheDocument())

    fireEvent.click(screen.getByLabelText('Test localhost'))
    const dialog = await screen.findByRole('dialog', { name: 'Test localhost' })
    expect(within(dialog).getByRole('status')).toHaveTextContent('Checking the connection…')

    release({ ok: true, error: null, checks: [] })
    await waitFor(() => expect(within(dialog).getByRole('status')).toHaveTextContent('Every check passed.'))
  })

  it('confirms before deleting, and only deletes on confirm', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    const del = vi.spyOn(api, 'deleteConnection').mockResolvedValue(undefined)
    renderPage()
    await waitFor(() => expect(screen.getByText('localhost')).toBeInTheDocument())

    fireEvent.click(screen.getByLabelText('Delete localhost'))
    expect(screen.getByRole('dialog', { name: 'Delete connection' })).toBeInTheDocument()
    expect(del).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(del).toHaveBeenCalledWith('c1'))
  })

  it('keeps a deleted connection gone when an older list answers last', async () => {
    let answerFirst: (c: Connection[]) => void = () => {}
    vi.spyOn(api, 'listConnections')
      .mockResolvedValueOnce([pg, azure])
      .mockReturnValueOnce(new Promise((r) => (answerFirst = r)))
      .mockResolvedValue([azure])
    vi.spyOn(api, 'deleteConnection').mockResolvedValue(undefined)
    renderPage()
    await screen.findByText('localhost')
    fireEvent.click(screen.getByRole('button', { name: /^Refresh/ }))
    fireEvent.click(screen.getByLabelText('Delete localhost'))
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await waitFor(() => expect(screen.queryByLabelText('Delete localhost')).toBeNull())
    await act(async () => answerFirst([pg, azure]))
    expect(screen.queryByLabelText('Delete localhost')).toBeNull()
  })

  it('sends one delete however often confirm is clicked', async () => {
    // L-25: the dialog got no busy prop, so a double-click sent two DELETEs and the second
    // toasted "Connection not found".
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    let finish: () => void = () => {}
    const del = vi
      .spyOn(api, 'deleteConnection')
      .mockReturnValue(new Promise<undefined>((r) => (finish = () => r(undefined))))
    renderPage()
    await waitFor(() => expect(screen.getByText('localhost')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('Delete localhost'))
    const confirm = screen.getByRole('button', { name: 'Delete' })
    fireEvent.click(confirm)
    await waitFor(() => expect(confirm).toBeDisabled())
    fireEvent.click(confirm)
    finish()
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Delete connection' })).toBeNull())
    expect(del).toHaveBeenCalledTimes(1)
  })

  it('does not claim deleting an in-use connection breaks its pipelines', async () => {
    // M-05: the dialog said pipelines would "stop working"; the server refuses instead.
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    renderPage()
    await waitFor(() => expect(screen.getByText('localhost')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('Delete localhost'))
    expect(screen.queryByText(/stop working/)).not.toBeInTheDocument()
    expect(screen.getByText(/No pipeline uses it/)).toBeInTheDocument()
  })

  it('counts the pipelines using each connection, linked to them, and names them before a delete', async () => {
    // #287: which pipelines were involved was learned only from the refusal.
    const used = {
      ...pg,
      pipelines: [
        { id: 'p1', name: 'orders' },
        { id: 'p2', name: 'refunds' },
      ],
    }
    vi.spyOn(api, 'listConnections').mockResolvedValue([used, { ...pg, id: 'c2', name: 'idle' }])
    const del = vi.spyOn(api, 'deleteConnection')
    renderPage()
    const count = await screen.findByRole('link', { name: '2 pipelines use localhost' })
    expect(count).toHaveTextContent('2')
    expect(count).toHaveAttribute('href', '/pipelines?connection=c1')

    // In use: the button says why and opens nothing, where a dialog with a dead Delete used to.
    const blocked = screen.getByLabelText('Delete localhost')
    expect(blocked).toHaveAttribute('aria-disabled', 'true')
    expect(blocked).toHaveAccessibleDescription('In use by 2 pipelines: orders, refunds')
    fireEvent.click(blocked)
    expect(screen.queryByRole('dialog')).toBeNull()

    fireEvent.click(screen.getByLabelText('Delete idle'))
    const free = screen.getByRole('dialog', { name: 'Delete connection' })
    expect(free).toHaveTextContent('idle will be removed. No pipeline uses it.')
    expect(within(free).getByRole('button', { name: 'Delete' })).toBeEnabled()
    expect(del).not.toHaveBeenCalled()
  })

  it('shows no pipelines column, and claims nothing in the dialog, to someone who may not view pipelines', async () => {
    signInAs(['connections:view', 'connections:delete'])
    vi.spyOn(api, 'listConnections').mockResolvedValue([{ ...pg, pipelines: null }])
    renderPage()
    await screen.findByText('localhost')
    expect(screen.queryByRole('columnheader', { name: 'Pipelines' })).toBeNull()
    fireEvent.click(screen.getByLabelText('Delete localhost'))
    const dialog = screen.getByRole('dialog', { name: 'Delete connection' })
    expect(dialog).toHaveTextContent("A connection in use by a pipeline can't be deleted")
    expect(within(dialog).getByRole('button', { name: 'Delete' })).toBeEnabled()
  })

  it('filters the list by name, and offers to clear a filter that matches nothing', async () => {
    // #290: the list had no filter at all.
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg, { ...pg, id: 'c2', name: 'warehouse' }])
    renderPage()
    await screen.findByText('warehouse')
    const filter = screen.getByRole('searchbox', { name: 'Filter connections by name' })
    fireEvent.change(filter, { target: { value: 'WARE' } })
    expect(screen.queryByText('localhost')).toBeNull()
    expect(screen.getByText('warehouse')).toBeInTheDocument()
    fireEvent.change(filter, { target: { value: 'zzz' } })
    expect(screen.getByText('No connections match “zzz”')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Clear filter' }))
    expect(screen.getByText('localhost')).toBeInTheDocument()
  })

  it('reports the server reason when the connection is in use', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    vi.spyOn(api, 'deleteConnection').mockRejectedValue(
      new ApiError(409, 'Used by pipelines: orders. Delete them first.'),
    )
    renderPage()
    await waitFor(() => expect(screen.getByText('localhost')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('Delete localhost'))
    const dialog = screen.getByRole('dialog', { name: 'Delete connection' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Delete' }))
    // In the dialog, as an alert: it was a toast, under the dialog's backdrop.
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/Used by pipelines: orders/)
  })

  it("lets the name link navigate by itself instead of also pushing the row's own navigation", async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    renderPage()
    await waitFor(() => expect(screen.getByText('localhost')).toBeInTheDocument())
    navigate.mockClear()

    fireEvent.click(screen.getByText('localhost'))
    fireEvent.click(screen.getByText('localhost'), { metaKey: true })
    expect(navigate).not.toHaveBeenCalled()
  })

  it('navigates to the edit page on row click', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    renderPage()
    await waitFor(() => expect(screen.getByText('localhost')).toBeInTheDocument())
    navigate.mockClear()

    fireEvent.click(screen.getByText('db'))
    expect(navigate).toHaveBeenCalledWith('/connections/c1/edit')
  })
})

describe('Connections empty state', () => {
  it('says loading, not empty, before the list arrives', () => {
    vi.spyOn(api, 'listConnections').mockReturnValue(new Promise<never>(() => {}))
    renderPage()
    expect(screen.getByText('Loading…')).toBeInTheDocument()
    expect(screen.queryByText('No connections yet')).toBeNull()
  })

  it('does not claim there are none when the load failed', async () => {
    vi.spyOn(api, 'listConnections').mockRejectedValue(new Error('gateway timeout'))
    renderPage()
    await waitFor(() => expect(screen.getByText(/gateway timeout/)).toBeInTheDocument())
    expect(screen.queryByText('No connections yet')).toBeNull()
  })
})

describe('Connections page access', () => {
  it('marks a restricted connection, and offers nothing that would use one the user may not', async () => {
    const mine = { ...pg, id: 'c3', name: 'shared', access_teams: ['team-1'], usable: true }
    const theirs = { ...pg, id: 'c4', name: 'finance', access_teams: [], usable: false }
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg, mine, theirs])
    renderPage()
    const financeRow = (await screen.findByText('finance')).closest('tr')!
    expect(financeRow).toHaveTextContent('Restricted')
    expect(screen.queryByRole('button', { name: 'Test finance' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Delete finance' })).toBeNull()
    expect(screen.queryByRole('link', { name: 'finance' })).toBeNull()
    // Restricted, but usable: everything is offered.
    expect(screen.getByRole('link', { name: 'shared' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Test shared' })).toBeInTheDocument()
    expect(screen.getByText('shared').closest('tr')).toHaveTextContent('Restricted')
    // Unrestricted: no tag.
    expect(screen.getByText('localhost').closest('tr')).not.toHaveTextContent('Restricted')
    // What the tag means is said once, visibly, not in a title only a mouse could reach.
    expect(screen.getByText(/^Restricted: only admins and the teams chosen for it/)).toBeVisible()
    expect(financeRow.querySelectorAll('[title]')).toHaveLength(0)
  })

  it('shows the limit of a connection that has one, and nothing for one that has none', async () => {
    const limited = { ...pg, id: 'c5', name: 'orders', max_concurrent_runs: 3 }
    const one = { ...pg, id: 'c6', name: 'single', max_concurrent_runs: 1 }
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg, limited, one])
    renderPage()
    expect((await screen.findByText('orders')).closest('tr')).toHaveTextContent('At most 3 at once')
    expect(screen.getByText('single').closest('tr')).toHaveTextContent('At most 1 at once')
    expect(screen.getByText('localhost').closest('tr')).not.toHaveTextContent(/at once/)
    // What the tag means is said once under the list, as Restricted's is.
    expect(
      screen.getByText('At most N at once: the most runs that use the connection at one time.'),
    ).toBeVisible()
  })

  it('says nothing about limits when no connection has one', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    renderPage()
    await screen.findByText('localhost')
    expect(screen.queryByText(/^At most N at once:/)).toBeNull()
  })

  it('says nothing about restriction when no connection is restricted', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    renderPage()
    await screen.findByText('localhost')
    expect(screen.queryByText(/^Restricted:/)).toBeNull()
  })
})

describe('Connections page, a connection’s state', () => {
  const two = {
    ...pg,
    pipelines: [
      { id: 'p1', name: 'orders' },
      { id: 'p2', name: 'users' },
    ],
  }

  it('says nothing of an active connection and tags a paused or disabled one', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([
      pg,
      { ...pg, id: 'c7', name: 'held', status: 'PAUSED' },
      { ...pg, id: 'c8', name: 'off', status: 'DISABLED' },
    ])
    renderPage()
    expect((await screen.findByText('held')).closest('tr')).toHaveTextContent('Paused')
    expect(screen.getByText('off').closest('tr')).toHaveTextContent('Disabled')
    const active = screen.getByText('localhost').closest('tr')!
    expect(active).not.toHaveTextContent('Paused')
    expect(active).not.toHaveTextContent('Disabled')
  })

  it('pauses a connection only once it is confirmed, saying what that stops', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([two])
    const set = vi.spyOn(api, 'setConnectionStatus').mockResolvedValue({ ...two, status: 'PAUSED' })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Pause localhost' }))

    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Nothing will run through localhost until it is resumed')
    expect(dialog).toHaveTextContent('Runs in progress finish, and queued runs wait')
    expect(dialog).toHaveTextContent('2 pipelines use it')
    expect(set).not.toHaveBeenCalled()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Pause connection' }))
    await waitFor(() => expect(set).toHaveBeenCalledWith('c1', 'pause'))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('disables a connection, saying no pipeline can then be created on it', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([two])
    const set = vi.spyOn(api, 'setConnectionStatus').mockResolvedValue({ ...two, status: 'DISABLED' })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Disable localhost' }))

    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('no pipeline can be created on it')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Disable connection' }))
    await waitFor(() => expect(set).toHaveBeenCalledWith('c1', 'disable'))
  })

  it('offers Resume for a paused connection, saying what will queue', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([{ ...two, status: 'PAUSED', max_concurrent_runs: 2 }])
    const set = vi.spyOn(api, 'setConnectionStatus').mockResolvedValue({ ...two, status: 'ACTIVE' })
    renderPage()
    expect(await screen.findByRole('button', { name: 'Resume localhost' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Pause localhost' })).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Resume localhost' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Pipelines that are due are queued at once')
    expect(dialog).toHaveTextContent('at most 2 at a time')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Resume connection' }))
    await waitFor(() => expect(set).toHaveBeenCalledWith('c1', 'resume'))
  })

  it('offers Enable, and no Pause, for a disabled connection', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([{ ...two, status: 'DISABLED' }])
    const set = vi.spyOn(api, 'setConnectionStatus').mockResolvedValue({ ...two, status: 'ACTIVE' })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Enable localhost' }))
    expect(screen.queryByRole('button', { name: /^(Pause|Resume) localhost/ })).toBeNull()

    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enable connection' }))
    await waitFor(() => expect(set).toHaveBeenCalledWith('c1', 'enable'))
  })

  it('keeps the dialog open with the server’s words when the change is refused', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([two])
    vi.spyOn(api, 'setConnectionStatus').mockRejectedValue(new Error('Cannot pause a disabled connection'))
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Pause localhost' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Pause connection' }))

    expect(await within(dialog).findByText('Cannot pause a disabled connection')).toBeInTheDocument()
  })

  it('offers none of it to someone who may not edit connections', async () => {
    signInAs(['connections:view', 'connections:use', 'pipelines:operate'])
    vi.spyOn(api, 'listConnections').mockResolvedValue([pg])
    renderPage()
    await screen.findByText('localhost')
    expect(screen.queryByRole('button', { name: /^(Pause|Disable) localhost/ })).toBeNull()
  })

  it('nor for a restricted connection the user may not use', async () => {
    vi.spyOn(api, 'listConnections').mockResolvedValue([{ ...pg, access_teams: [], usable: false }])
    renderPage()
    await screen.findByText('localhost')
    expect(screen.queryByRole('button', { name: /^(Pause|Disable) localhost/ })).toBeNull()
  })
})
