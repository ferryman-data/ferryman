import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { signInAs } from '../test/signIn'
import Catalog from './Catalog'
import {
  api,
  ApiError,
  type Connection,
  type ConnectorCatalogEntry,
  type DestinationTableInfo,
  type DestinationTables,
  type Pipeline,
} from '../api/client'

afterEach(() => vi.restoreAllMocks())

const catalog = [
  { name: 'postgres', display_name: 'PostgreSQL', namespace: { key: 'schema', label: 'Schema' } },
  {
    name: 'azureblob',
    display_name: 'Azure Blob Storage',
    namespace: { key: 'container', label: 'Container', separator: '/' },
  },
] as ConnectorCatalogEntry[]

const conn = (over: Partial<Connection>): Connection => ({
  id: 'wh',
  name: 'warehouse',
  roles: ['destination'],
  connector: 'postgres',
  config: {},
  database_key: 'k',
  server: 'db.internal',
  access_roles: null,
  cloud_credential: null,
  usable: true,
  ...over,
})

const tables: DestinationTables = {
  cut: false,
  pipelines_shown: true,
  tables: [
    { name: 'orders', ferryman: true, rows: 1200, pipeline: { id: 'p1', name: 'orders copy' } },
    { name: 'kept', ferryman: true, rows: null, pipeline: null },
    { name: 'theirs', ferryman: false, rows: 5, pipeline: null },
  ],
}

const orders: DestinationTableInfo = {
  namespace: 'analytics',
  name: 'orders',
  columns: [
    { name: 'id', type: 'integer', nullable: false },
    { name: 'note', type: 'text', nullable: true },
  ],
  key: ['id'],
  rows: 1200,
  bytes: 2048,
  ferryman: true,
  pipeline: { id: 'p1', name: 'orders copy' },
  pipelines_shown: true,
}

function setup(connections: Connection[] = [conn({}), conn({ id: 'src', name: 'crm', roles: ['source'] })]) {
  vi.spyOn(api, 'catalogConnectors').mockResolvedValue(catalog)
  vi.spyOn(api, 'listConnections').mockResolvedValue(connections)
  const namespaces = vi
    .spyOn(api, 'listNamespaces')
    .mockResolvedValue({ namespaces: ['analytics', 'public'] })
  const listTables = vi.spyOn(api, 'listDestinationTables').mockResolvedValue(tables)
  const describe = vi.spyOn(api, 'describeDestinationTable').mockResolvedValue(orders)
  vi.spyOn(api, 'listTargets').mockResolvedValue({
    targets: [{ namespace: 'analytics', table: 'orders', pipeline: { id: 'p1', name: 'orders copy' } }],
  })
  vi.spyOn(api, 'getPipeline').mockResolvedValue({
    id: 'p1',
    stream: 'orders',
    source_connection_name: 'crm',
    reads_from: { namespace: 'sales', table: 'orders', separator: '.' },
    last_run: {
      id: 'r1',
      status: 'SUCCEEDED',
      queued_at: '2026-11-08T10:00:00Z',
      completed_at: '2026-11-08T10:01:00Z',
    },
  } as Pipeline)
  render(
    <MemoryRouter>
      <Catalog />
    </MemoryRouter>,
  )
  return { namespaces, listTables, describe }
}

const tree = () => screen.getByRole('navigation', { name: 'Destinations' })
const pane = () => screen.getByRole('region', { name: 'Details' })

describe('Catalog', () => {
  beforeEach(() => signInAs('ADMIN'))

  it('groups destinations under their product name and leaves sources out', async () => {
    setup([
      conn({}),
      conn({ id: 'lake', name: 'lake', connector: 'azureblob' }),
      conn({ id: 'src', name: 'crm', roles: ['source'] }),
    ])
    await within(tree()).findByRole('button', { name: 'warehouse' })
    expect(within(tree()).getByText('PostgreSQL')).toBeInTheDocument()
    expect(within(tree()).getByText('Azure Blob Storage')).toBeInTheDocument()
    expect(within(tree()).queryByRole('button', { name: 'crm' })).toBeNull()
  })

  it('reads each level when it opens, and shows each level in the pane', async () => {
    const { namespaces, listTables, describe } = setup()
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    expect(namespaces).toHaveBeenCalledWith('wh', 'destination')
    expect(await within(pane()).findByRole('heading', { name: 'warehouse' })).toBeInTheDocument()
    expect(within(pane()).getByText('db.internal')).toBeInTheDocument()
    // What Ferryman writes here, from the control plane.
    expect(await within(pane()).findByRole('link', { name: 'orders copy' })).toHaveAttribute(
      'href',
      '/pipelines/p1',
    )
    expect(listTables).not.toHaveBeenCalled()

    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    expect(listTables).toHaveBeenCalledWith('wh', 'analytics')
    await within(pane()).findByText('theirs')
    const rows = within(pane()).getAllByRole('row')
    expect(rows.map((r) => r.textContent)).toEqual([
      'TableFerrymanPipelineRows',
      'orders—orders copy≈ 1,200',
      'keptNo pipeline——',
      'theirs——≈ 5',
    ])
    expect(describe).not.toHaveBeenCalled()

    fireEvent.click(within(tree()).getByRole('button', { name: 'orders' }))
    expect(describe).toHaveBeenCalledWith('wh', 'analytics', 'orders')
    expect(await within(pane()).findByRole('heading', { name: 'analytics.orders' })).toBeInTheDocument()
    expect(within(pane()).getByText('2.0 KB')).toBeInTheDocument()
    // Where its pipeline reads, in the pane's foot.
    expect(await within(pane()).findByText(/^Reads from crm ·/)).toBeInTheDocument()
    expect(within(pane()).getByText('sales.orders')).toBeInTheDocument()
    // A table is a leaf: its columns are in the details only, with the key marked.
    expect(within(tree()).queryByText('note')).toBeNull()
    expect(within(tree()).queryByRole('button', { name: 'Open orders' })).toBeNull()
    expect(within(tree()).getByRole('button', { name: 'orders' })).not.toHaveAttribute('aria-expanded')
    // Nulls in words: a lone tick in a column of blanks was easy to miss.
    expect(within(pane()).getByRole('columnheader', { name: 'Nulls' })).toBeInTheDocument()
    const id = within(pane()).getByText('id').closest('tr')!
    expect(id).toHaveTextContent('Key')
    expect(id).toHaveTextContent('Not allowed')
    const note = within(pane()).getByText('note', { selector: 'td' }).closest('tr')!
    expect(note).toHaveTextContent('Allowed')
    expect(note).not.toHaveTextContent('Not allowed')
  })

  it("moves focus to the pane's heading when a level is chosen from the pane", async () => {
    setup()
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    // A table's name in the pane goes with the namespace's level.
    fireEvent.click(await within(pane()).findByRole('button', { name: 'orders' }))
    await waitFor(() =>
      expect(within(pane()).getByRole('heading', { name: 'analytics.orders' })).toHaveFocus(),
    )
    // And so does the breadcrumb pressed.
    fireEvent.click(within(pane()).getByRole('button', { name: 'analytics' }))
    await waitFor(() => expect(within(pane()).getByRole('heading', { name: 'analytics' })).toHaveFocus())
    fireEvent.click(within(pane()).getByRole('button', { name: 'warehouse' }))
    await waitFor(() => expect(within(pane()).getByRole('heading', { name: 'warehouse' })).toHaveFocus())
  })

  it('marks a table no pipeline writes in the tree, and filters to Ferryman tables', async () => {
    setup()
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    const kept = await within(tree()).findByRole('button', { name: /^kept/ })
    expect(kept).toHaveTextContent('No pipeline')
    expect(within(tree()).getByRole('button', { name: 'theirs' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('switch', { name: 'Only tables Ferryman writes or wrote' }))
    expect(within(tree()).queryByRole('button', { name: 'theirs' })).toBeNull()
    expect(within(pane()).queryByText('theirs')).toBeNull()
    expect(within(tree()).getByRole('button', { name: 'orders' })).toBeInTheDocument()
  })

  it("shows a table's own pipeline when another table's was shown before", async () => {
    setup()
    vi.mocked(api.listDestinationTables).mockResolvedValue({
      ...tables,
      tables: [
        tables.tables[0],
        { name: 'refunds', ferryman: true, rows: 3, pipeline: { id: 'p2', name: 'refunds copy' } },
      ],
    })
    vi.mocked(api.describeDestinationTable).mockImplementation(async (_c, _n, name) => ({
      ...orders,
      name,
      pipeline: name === 'orders' ? orders.pipeline : { id: 'p2', name: 'refunds copy' },
    }))
    // Going back to a table already described keeps the pane mounted: its pipeline is asked for
    // again and doesn't answer, so the other table's must not stay on screen meanwhile.
    let asked = 0
    vi.mocked(api.getPipeline).mockImplementation((id) => {
      asked += 1
      if (asked > 2) return new Promise<Pipeline>(() => {})
      const source = id === 'p1' ? 'crm' : 'billing'
      return Promise.resolve({
        id,
        stream: id,
        source_connection_name: source,
        reads_from: null,
        last_run: null,
      } as unknown as Pipeline)
    })
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'orders' }))
    expect(await within(pane()).findByText(/^Reads from crm ·/)).toBeInTheDocument()
    fireEvent.click(within(tree()).getByRole('button', { name: 'refunds' }))
    expect(await within(pane()).findByText(/^Reads from billing ·/)).toBeInTheDocument()
    expect(within(pane()).queryByText(/^Reads from crm ·/)).toBeNull()
    fireEvent.click(within(tree()).getByRole('button', { name: 'orders' }))
    await within(pane()).findByRole('heading', { name: 'analytics.orders' })
    expect(within(pane()).queryByText(/^Reads from billing ·/)).toBeNull()
  })

  it('never says "no pipeline" to someone who may not view pipelines', async () => {
    signInAs(['connections:view', 'connections:use'])
    setup()
    vi.mocked(api.listDestinationTables).mockResolvedValue({
      ...tables,
      pipelines_shown: false,
      tables: tables.tables.map((t) => ({ ...t, pipeline: null })),
    })
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    await within(pane()).findByRole('heading', { name: 'warehouse' })
    expect(api.listTargets).not.toHaveBeenCalled()
    expect(within(pane()).queryByText('Tables Ferryman writes here')).toBeNull()

    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    await within(pane()).findByText('orders')
    expect(within(pane()).queryByText('No pipeline')).toBeNull()
    expect(within(pane()).getAllByText('Ferryman table')).toHaveLength(2)
    expect(within(pane()).queryByRole('columnheader', { name: 'Pipeline' })).toBeNull()

    // Opening one keeps the mark, still without naming a pipeline.
    vi.mocked(api.describeDestinationTable).mockResolvedValue({
      ...orders,
      pipeline: null,
      pipelines_shown: false,
    })
    fireEvent.click(within(tree()).getByRole('button', { name: 'orders' }))
    await within(pane()).findByRole('heading', { name: 'analytics.orders' })
    expect(within(pane()).getByText('Ferryman table')).toBeInTheDocument()
    expect(within(pane()).queryByText('No pipeline')).toBeNull()
  })

  it('shows a level that fails on its own node, and the rest still opens', async () => {
    const { namespaces } = setup([conn({}), conn({ id: 'dw', name: 'dw' })])
    namespaces.mockImplementation((id) =>
      id === 'wh'
        ? Promise.reject(new ApiError(400, 'Could not reach the server'))
        : Promise.resolve({ namespaces: ['sales'] }),
    )
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    expect(await within(tree()).findByRole('alert')).toHaveTextContent('Could not reach the server')
    fireEvent.click(within(tree()).getByRole('button', { name: 'dw' }))
    expect(await within(tree()).findByRole('button', { name: 'sales' })).toBeInTheDocument()
  })

  it('says a listing was cut short even when the filter leaves nothing of it', async () => {
    setup()
    vi.mocked(api.listDestinationTables).mockResolvedValue({
      cut: true,
      pipelines_shown: true,
      tables: [{ name: 'theirs', ferryman: false, rows: null, pipeline: null }],
    })
    fireEvent.click(screen.getByRole('switch', { name: 'Only tables Ferryman writes or wrote' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'Open warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'Open analytics' }))
    expect(await within(tree()).findByText('No table Ferryman writes or wrote')).toBeInTheDocument()
    expect(within(tree()).getByText(/Only the first tables found are listed\./)).toBeInTheDocument()
  })

  it('narrows the tables read by name, in the tree and in the pane', async () => {
    // #289: finding a table by name meant opening every schema and reading down it.
    setup()
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    await within(pane()).findByRole('button', { name: 'orders' })
    const all = within(pane()).getAllByRole('row').length
    fireEvent.change(screen.getByLabelText('Table name contains'), { target: { value: 'ORD' } })
    expect(within(tree()).getByRole('button', { name: 'orders' })).toBeInTheDocument()
    expect(within(pane()).getAllByRole('row').length).toBeLessThan(all)
    expect(within(pane()).getByRole('button', { name: 'orders' })).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Table name contains'), { target: { value: 'zzz' } })
    expect(within(tree()).getByText('No table with that in its name')).toBeInTheDocument()
    fireEvent.click(within(pane()).getByRole('button', { name: 'Show every table' }))
    expect(screen.getByLabelText('Table name contains')).toHaveValue('')
    expect(within(pane()).getAllByRole('row')).toHaveLength(all)
  })

  it('reads the chosen level again on Refresh, keeping the tree open', async () => {
    // #289: a table a run just made showed only after a reload of the page.
    const { namespaces } = setup()
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    await within(tree()).findByRole('button', { name: 'orders' })
    expect(api.listDestinationTables).toHaveBeenCalledTimes(1)

    vi.mocked(api.listDestinationTables).mockResolvedValue({
      ...tables,
      tables: [...tables.tables, { name: 'new_today', ferryman: true, rows: 3, pipeline: null }],
    })
    fireEvent.click(within(pane()).getByRole('button', { name: 'Refresh analytics' }))
    expect(await within(tree()).findByRole('button', { name: /^new_today/ })).toBeInTheDocument()
    expect(api.listDestinationTables).toHaveBeenCalledTimes(2)
    expect(namespaces).toHaveBeenCalledTimes(1)
  })

  it('asks once for a level refreshed twice while it is being read', async () => {
    // Review of #364: Refresh skipped the in-flight guard, so two answers for one level could
    // land in either order.
    setup()
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    await within(tree()).findByRole('button', { name: 'orders' })
    vi.mocked(api.listDestinationTables).mockReturnValue(new Promise(() => {}))
    const refresh = within(pane()).getByRole('button', { name: 'Refresh analytics' })
    fireEvent.click(refresh)
    fireEvent.click(refresh)
    expect(api.listDestinationTables).toHaveBeenCalledTimes(2)
  })

  it('reads a namespace again only once a search of it has answered', async () => {
    // Review of #364: a refresh during a search dropped the search's answer, or let it put a
    // table back into the newer listing.
    setup()
    vi.mocked(api.listDestinationTables).mockResolvedValue({ ...tables, cut: true })
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    await within(tree()).findByRole('button', { name: 'orders' })
    fireEvent.change(screen.getByLabelText('Table name contains'), { target: { value: 'or' } })
    vi.mocked(api.listDestinationTables).mockReturnValue(new Promise(() => {}))
    fireEvent.click(within(tree()).getByRole('button', { name: /^Search all of analytics/ }))
    expect(api.listDestinationTables).toHaveBeenCalledTimes(2)

    fireEvent.click(within(pane()).getByRole('button', { name: 'Refresh analytics' }))
    expect(api.listDestinationTables).toHaveBeenCalledTimes(2)
    // The listing it had is still on screen.
    expect(within(tree()).getByRole('button', { name: 'orders' })).toBeInTheDocument()
  })

  it('asks the server for names past a cut listing, by the start typed, and adds what it finds', async () => {
    // #289: with a cut listing there was no way to reach a table past the cut.
    setup()
    vi.mocked(api.listDestinationTables).mockResolvedValue({ ...tables, cut: true })
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    expect(
      await within(tree()).findByText(/Type the start of a name above to search the rest\./),
    ).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Table name contains'), { target: { value: 'late/' } })
    vi.mocked(api.listDestinationTables).mockResolvedValue({
      cut: false,
      pipelines_shown: true,
      tables: [{ name: 'late/arrivals', ferryman: true, rows: null, pipeline: null }],
    })
    fireEvent.click(
      within(tree()).getByRole('button', { name: 'Search all of analytics for names starting with “late/”' }),
    )
    expect(await within(tree()).findByRole('button', { name: /^late\/arrivals/ })).toBeInTheDocument()
    expect(api.listDestinationTables).toHaveBeenLastCalledWith('wh', 'analytics', 'late/')
    // Still a cut listing: the search added to it, it did not make it whole.
    expect(within(tree()).getByText(/Only the first tables found are listed\./)).toBeInTheDocument()
  })

  it('lists a connection the user may not use, and reads nothing from it', async () => {
    const { namespaces } = setup([conn({ usable: false, access_roles: [] })])
    const node = await within(tree()).findByRole('button', { name: /^warehouse/ })
    expect(node).toHaveTextContent('Restricted')
    expect(within(tree()).queryByRole('button', { name: 'Open warehouse' })).toBeNull()
    fireEvent.click(node)
    expect(await within(pane()).findByText(/You don't have access to this connection/)).toBeInTheDocument()
    expect(namespaces).not.toHaveBeenCalled()
    // What Ferryman writes there comes from the control plane, not through the connection.
    expect(await within(pane()).findByRole('link', { name: 'orders copy' })).toBeInTheDocument()
  })

  it('says on the name whether a node is open, since choosing it opens it', async () => {
    setup([conn({}), conn({ id: 'r', name: 'restricted', usable: false, access_roles: [] })])
    const name = await within(tree()).findByRole('button', { name: 'warehouse' })
    expect(name).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(name)
    await within(tree()).findByRole('button', { name: 'analytics' })
    expect(name).toHaveAttribute('aria-expanded', 'true')
    // A node that can't open says nothing of it.
    expect(within(tree()).getByRole('button', { name: /^restricted/ })).not.toHaveAttribute('aria-expanded')
  })

  it('asks once for a level opened by its chevron and then chosen while it loads', async () => {
    const { namespaces } = setup()
    fireEvent.click(await within(tree()).findByRole('button', { name: 'Open warehouse' }))
    fireEvent.click(within(tree()).getByRole('button', { name: 'warehouse' }))
    expect(await within(tree()).findByRole('button', { name: 'analytics' })).toBeInTheDocument()
    expect(namespaces).toHaveBeenCalledTimes(1)
    expect(api.listTargets).toHaveBeenCalledTimes(1)
  })

  it('asks again for a level that failed', async () => {
    const { namespaces } = setup()
    namespaces.mockRejectedValueOnce(new ApiError(400, 'Could not reach the server'))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'Open warehouse' }))
    expect(await within(tree()).findByRole('alert')).toHaveTextContent('Could not reach the server')
    fireEvent.click(within(tree()).getByRole('button', { name: 'Close warehouse' }))
    fireEvent.click(within(tree()).getByRole('button', { name: 'Open warehouse' }))
    expect(await within(tree()).findByRole('button', { name: 'analytics' })).toBeInTheDocument()
    expect(namespaces).toHaveBeenCalledTimes(2)
  })

  it('opens and closes a node from its own toggle without choosing it', async () => {
    const { namespaces } = setup()
    const toggle = await within(tree()).findByRole('button', { name: 'Open warehouse' })
    fireEvent.click(toggle)
    expect(namespaces).toHaveBeenCalledTimes(1)
    expect(await within(tree()).findByRole('button', { name: 'analytics' })).toBeInTheDocument()
    expect(within(pane()).getByRole('heading', { name: 'Choose a destination' })).toBeInTheDocument()
    fireEvent.click(within(tree()).getByRole('button', { name: 'Close warehouse' }))
    await waitFor(() => expect(within(tree()).queryByRole('button', { name: 'analytics' })).toBeNull())
  })

  it('says so when there is no destination yet', async () => {
    setup([conn({ id: 'src', name: 'crm', roles: ['source'] })])
    expect(await screen.findByText('No destination connections yet')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Add a destination' })).toHaveAttribute(
      'href',
      '/connections/new',
    )
  })
})
