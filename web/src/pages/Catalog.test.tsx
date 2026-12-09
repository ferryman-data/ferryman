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
  access_teams: null,
  cloud_credential: null,
  usable: true,
  ...over,
})

const targets = [
  { namespace: 'analytics', table: 'orders', pipeline: { id: 'p1', name: 'orders copy' } },
  { namespace: 'analytics', table: 'refunds', pipeline: { id: 'p2', name: 'refunds copy' } },
  { namespace: 'sales', table: 'leads', pipeline: { id: 'p3', name: 'leads copy' } },
]

const orders: DestinationTableInfo = {
  namespace: 'analytics',
  name: 'orders',
  exists: true,
  columns: [
    { name: 'id', type: 'integer', nullable: false },
    { name: 'note', type: 'text', nullable: true },
  ],
  key: ['id'],
  rows: 1200,
  bytes: 2048,
  pipeline: { id: 'p1', name: 'orders copy' },
}

function setup(connections: Connection[] = [conn({}), conn({ id: 'src', name: 'crm', roles: ['source'] })]) {
  vi.spyOn(api, 'catalogConnectors').mockResolvedValue(catalog)
  vi.spyOn(api, 'listConnections').mockResolvedValue(connections)
  const listTargets = vi.spyOn(api, 'listTargets').mockResolvedValue({ targets })
  const describe = vi.spyOn(api, 'describeDestinationTable').mockResolvedValue(orders)
  vi.spyOn(api, 'pipelineSchemaChanges').mockResolvedValue({ items: [], total: 0 })
  vi.spyOn(api, 'getPipeline').mockResolvedValue({
    id: 'p1',
    created_at: '2025-10-03T11:42:00Z',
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
  return { listTargets, describe }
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

  it("shows only what pipelines write, from the control plane, and reads a table when it's opened", async () => {
    // #449: the tree is the tables pipelines write, never a listing of the destination.
    const { listTargets, describe } = setup()
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    expect(listTargets).toHaveBeenCalledWith('wh')
    expect(await within(pane()).findByRole('heading', { name: 'warehouse' })).toBeInTheDocument()
    expect(within(pane()).getByText('db.internal')).toBeInTheDocument()
    expect(await within(pane()).findByRole('link', { name: 'orders copy' })).toHaveAttribute(
      'href',
      '/pipelines/p1',
    )
    // Two schemas written.
    expect(within(pane()).getByText('Schemas written').nextSibling).toHaveTextContent('2')
    expect(await within(tree()).findByRole('button', { name: 'analytics' })).toBeInTheDocument()
    expect(within(tree()).getByRole('button', { name: 'sales' })).toBeInTheDocument()

    fireEvent.click(within(tree()).getByRole('button', { name: 'analytics' }))
    await within(pane()).findByRole('heading', { name: 'analytics' })
    const rows = within(pane()).getAllByRole('row')
    expect(rows.map((r) => r.textContent)).toEqual([
      'TablePipeline',
      'ordersorders copy',
      'refundsrefunds copy',
    ])
    expect(describe).not.toHaveBeenCalled()

    fireEvent.click(within(tree()).getByRole('button', { name: 'orders' }))
    expect(describe).toHaveBeenCalledWith('wh', 'analytics', 'orders')
    expect(await within(pane()).findByRole('heading', { name: 'analytics.orders' })).toBeInTheDocument()
    expect(within(pane()).getByText('≈ 1,200')).toBeInTheDocument()
    expect(within(pane()).getByText('2.0 KB')).toBeInTheDocument()
    expect(await within(pane()).findByText(/^Reads from crm ·/)).toBeInTheDocument()
    expect(within(pane()).getByText('sales.orders')).toBeInTheDocument()
    // A table is a leaf: its columns are in the details only, with the key marked.
    expect(within(tree()).queryByText('note')).toBeNull()
    expect(within(tree()).getByRole('button', { name: 'orders' })).not.toHaveAttribute('aria-expanded')
    // Nulls in words: a lone tick in a column of blanks was easy to miss.
    const id = within(pane()).getByText('id').closest('tr')!
    expect(id).toHaveTextContent('Key')
    expect(id).toHaveTextContent('Not allowed')
    const note = within(pane()).getByText('note', { selector: 'td' }).closest('tr')!
    expect(note).toHaveTextContent('Allowed')
    expect(note).not.toHaveTextContent('Not allowed')
  })

  it("says a table its pipeline hasn't made yet is not made, with no figures for it", async () => {
    setup()
    vi.mocked(api.describeDestinationTable).mockResolvedValue({
      ...orders,
      exists: false,
      columns: [],
      key: [],
      rows: null,
      bytes: null,
    })
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    fireEvent.click(within(tree()).getByRole('button', { name: 'orders' }))
    expect(
      await within(pane()).findByText('Not made yet: its pipeline makes the table on its first run.'),
    ).toBeInTheDocument()
    expect(within(pane()).queryByText('Rows')).toBeNull()
    expect(within(pane()).queryByText('Size')).toBeNull()
    expect(within(pane()).queryByRole('columnheader', { name: 'Column' })).toBeNull()
    expect(within(pane()).getByRole('link', { name: 'orders copy' })).toBeInTheDocument()
  })

  it("reads a table's figures and columns again on Refresh, keeping them on screen meanwhile", async () => {
    const { describe } = setup()
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    fireEvent.click(within(tree()).getByRole('button', { name: 'orders' }))
    await within(pane()).findByText('≈ 1,200')
    expect(describe).toHaveBeenCalledTimes(1)

    let answer: (info: DestinationTableInfo) => void = () => {}
    describe.mockReturnValue(new Promise((r) => (answer = r)))
    const refresh = within(pane()).getByRole('button', { name: 'Refresh analytics.orders' })
    fireEvent.click(refresh)
    // Asked once however often it is pressed while it reads.
    fireEvent.click(refresh)
    expect(describe).toHaveBeenCalledTimes(2)
    expect(within(pane()).getByText('≈ 1,200')).toBeInTheDocument()
    expect(within(pane()).getAllByRole('table')[0]).toHaveAttribute('aria-busy', 'true')

    answer({
      ...orders,
      rows: 1500,
      columns: [...orders.columns, { name: 'added', type: 'text', nullable: true }],
    })
    expect(await within(pane()).findByText('≈ 1,500')).toBeInTheDocument()
    expect(within(pane()).getByText('added')).toBeInTheDocument()
    // And its pipeline again, for the run that changed it.
    await waitFor(() => expect(api.getPipeline).toHaveBeenCalledTimes(2))
    expect(within(pane()).getAllByRole('table')[0]).not.toHaveAttribute('aria-busy')
    // And its schema changes: that run may have made one.
    expect(api.pipelineSchemaChanges).toHaveBeenCalledTimes(2)
  })

  const openOrders = async () => {
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'orders' }))
  }
  const change = (n: number) => ({
    id: `e${n}`,
    changed_at: '2026-12-08T02:30:00Z',
    run_id: n === 1 ? 'r9' : null,
    changes: [{ column: `c${n}`, change: 'added' as const, to: 'text' }],
  })

  it("lists a table's schema changes under its columns, down to when its pipeline was created", async () => {
    setup()
    vi.mocked(api.pipelineSchemaChanges).mockResolvedValue({ items: [change(1), change(2)], total: 2 })
    await openOrders()
    expect(await within(pane()).findByRole('heading', { name: 'Schema changes' })).toBeInTheDocument()
    const row = (await within(pane()).findByText('c1')).closest('tr') as HTMLElement
    expect(row).toHaveTextContent('Column c1 added (text)')
    expect(within(pane()).getByText('c1').tagName).toBe('STRONG')
    expect(api.pipelineSchemaChanges).toHaveBeenCalledWith('p1', { limit: 10, offset: 0 })
    // The run that made a change opens on its pipeline's page; one deleted since says so.
    expect(within(row).getByRole('link', { name: 'View run' })).toHaveAttribute(
      'href',
      '/pipelines/p1?run=r9',
    )
    expect(within(pane()).getByText('No longer kept')).toBeInTheDocument()
    expect((await within(pane()).findByText('Pipeline created')).closest('tr')).toHaveTextContent('2025')
    expect(within(pane()).queryByRole('link', { name: 'View all schema changes' })).toBeNull()
  })

  it("shows none of a pipeline's changes once Refresh finds another pipeline writing the table", async () => {
    setup()
    vi.mocked(api.pipelineSchemaChanges).mockResolvedValue({ items: [change(1)], total: 1 })
    await openOrders()
    expect(await within(pane()).findByText('c1')).toBeInTheDocument()
    // Deleted and made again: the new pipeline's history can't be read, and the old one's is gone.
    vi.mocked(api.describeDestinationTable).mockResolvedValue({
      ...orders,
      pipeline: { id: 'p9', name: 'orders again' },
    })
    vi.mocked(api.pipelineSchemaChanges).mockRejectedValue(new Error('boom'))
    fireEvent.click(within(pane()).getByRole('button', { name: 'Refresh analytics.orders' }))
    expect(await within(pane()).findByRole('alert')).toHaveTextContent('boom')
    expect(api.pipelineSchemaChanges).toHaveBeenLastCalledWith('p9', { limit: 10, offset: 0 })
    expect(within(pane()).queryByText('c1')).toBeNull()
    expect(within(pane()).queryByRole('link', { name: 'View run' })).toBeNull()
  })

  it('lists only the latest changes of a longer history, with the way to the rest', async () => {
    setup()
    vi.mocked(api.pipelineSchemaChanges).mockResolvedValue({
      items: Array.from({ length: 10 }, (_, i) => change(i + 1)),
      total: 34,
    })
    await openOrders()
    expect(await within(pane()).findByText('c10')).toBeInTheDocument()
    expect(within(pane()).getByText(/The latest 10 of 34\./)).toBeInTheDocument()
    expect(within(pane()).getByRole('link', { name: 'View all schema changes' })).toHaveAttribute(
      'href',
      '/pipelines/p1?view=schema',
    )
    // Where the pipeline was created is the end of the history, which isn't in sight.
    await waitFor(() => expect(api.getPipeline).toHaveBeenCalled())
    expect(within(pane()).queryByText('Pipeline created')).toBeNull()
  })

  it('asks for no schema changes of someone who may not see runs', async () => {
    signInAs(['connections:view', 'connections:use', 'pipelines:view'])
    setup()
    await openOrders()
    expect(await within(pane()).findByRole('heading', { name: 'Columns' })).toBeInTheDocument()
    expect(within(pane()).queryByRole('heading', { name: 'Schema changes' })).toBeNull()
    expect(api.pipelineSchemaChanges).not.toHaveBeenCalled()
  })

  it('says so when the schema changes could not be read, and still shows the columns', async () => {
    setup()
    vi.mocked(api.pipelineSchemaChanges).mockRejectedValue(new Error('boom'))
    await openOrders()
    expect(await within(pane()).findByRole('alert')).toHaveTextContent('boom')
    expect(within(pane()).getByText('note')).toBeInTheDocument()
  })

  it('reads what pipelines write again on Refresh at a connection or schema, keeping the tree open', async () => {
    const { listTargets } = setup()
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    await within(tree()).findByRole('button', { name: 'orders' })
    listTargets.mockResolvedValue({
      targets: [
        ...targets,
        { namespace: 'analytics', table: 'new_today', pipeline: { id: 'p4', name: 'new copy' } },
      ],
    })
    fireEvent.click(within(pane()).getByRole('button', { name: 'Refresh analytics' }))
    expect(await within(tree()).findByRole('button', { name: 'new_today' })).toBeInTheDocument()
    expect(listTargets).toHaveBeenCalledTimes(2)
  })

  it("moves focus to the pane's heading when a level is chosen from the pane", async () => {
    setup()
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    fireEvent.click(await within(pane()).findByRole('button', { name: 'orders' }))
    await waitFor(() =>
      expect(within(pane()).getByRole('heading', { name: 'analytics.orders' })).toHaveFocus(),
    )
    fireEvent.click(within(pane()).getByRole('button', { name: 'analytics' }))
    await waitFor(() => expect(within(pane()).getByRole('heading', { name: 'analytics' })).toHaveFocus())
    fireEvent.click(within(pane()).getByRole('button', { name: 'warehouse' }))
    await waitFor(() => expect(within(pane()).getByRole('heading', { name: 'warehouse' })).toHaveFocus())
  })

  it("shows a table's own pipeline when another table's was shown before", async () => {
    setup()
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

  it('says so when no pipeline writes to a destination', async () => {
    const { listTargets } = setup()
    listTargets.mockResolvedValue({ targets: [] })
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    expect(await within(tree()).findByText('No pipeline writes here')).toBeInTheDocument()
    expect(within(pane()).getByText('No pipeline writes here')).toBeInTheDocument()
  })

  it('shows a level that fails on its own node, and the rest still opens', async () => {
    const { listTargets } = setup([conn({}), conn({ id: 'dw', name: 'dw' })])
    listTargets.mockImplementation((id) =>
      id === 'wh'
        ? Promise.reject(new ApiError(400, 'Could not reach the server'))
        : Promise.resolve({ targets }),
    )
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    expect(await within(tree()).findByRole('alert')).toHaveTextContent('Could not reach the server')
    fireEvent.click(within(tree()).getByRole('button', { name: 'dw' }))
    expect(await within(tree()).findByRole('button', { name: 'sales' })).toBeInTheDocument()
  })

  it('narrows the tables by name, in the tree and in the pane', async () => {
    // #289: finding a table by name meant opening every schema and reading down it.
    setup()
    fireEvent.click(await within(tree()).findByRole('button', { name: 'warehouse' }))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'analytics' }))
    await within(pane()).findByRole('button', { name: 'orders' })
    const all = within(pane()).getAllByRole('row').length
    fireEvent.change(screen.getByLabelText('Table name contains'), { target: { value: 'ORD' } })
    expect(within(tree()).getByRole('button', { name: 'orders' })).toBeInTheDocument()
    expect(within(tree()).queryByRole('button', { name: 'refunds' })).toBeNull()
    expect(within(pane()).getAllByRole('row').length).toBeLessThan(all)

    fireEvent.change(screen.getByLabelText('Table name contains'), { target: { value: 'zzz' } })
    expect(within(tree()).getByText('No table with that in its name')).toBeInTheDocument()
    fireEvent.click(within(pane()).getByRole('button', { name: 'Show every table' }))
    expect(screen.getByLabelText('Table name contains')).toHaveValue('')
    expect(within(pane()).getAllByRole('row')).toHaveLength(all)
  })

  it('lists a connection the user may not use, and reads nothing through it', async () => {
    const { listTargets, describe } = setup([conn({ usable: false, access_teams: [] })])
    const node = await within(tree()).findByRole('button', { name: /^warehouse/ })
    expect(node).toHaveTextContent('Restricted')
    expect(within(tree()).queryByRole('button', { name: 'Open warehouse' })).toBeNull()
    fireEvent.click(node)
    expect(await within(pane()).findByText(/You don't have access to this connection/)).toBeInTheDocument()
    // What Ferryman writes there comes from the control plane, not through the connection.
    expect(listTargets).toHaveBeenCalledWith('wh')
    expect(await within(pane()).findByRole('link', { name: 'orders copy' })).toBeInTheDocument()
    // Its tables are named, never opened.
    expect(within(pane()).queryByRole('button', { name: 'analytics.orders' })).toBeNull()
    expect(within(pane()).getByText('analytics.orders')).toBeInTheDocument()
    expect(describe).not.toHaveBeenCalled()
  })

  it('says on the name whether a node is open, since choosing it opens it', async () => {
    setup([conn({}), conn({ id: 'r', name: 'restricted', usable: false, access_teams: [] })])
    const name = await within(tree()).findByRole('button', { name: 'warehouse' })
    expect(name).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(name)
    await within(tree()).findByRole('button', { name: 'analytics' })
    expect(name).toHaveAttribute('aria-expanded', 'true')
    // A node that can't open says nothing of it.
    expect(within(tree()).getByRole('button', { name: /^restricted/ })).not.toHaveAttribute('aria-expanded')
  })

  it('asks once for a level opened by its chevron and then chosen while it loads', async () => {
    const { listTargets } = setup()
    fireEvent.click(await within(tree()).findByRole('button', { name: 'Open warehouse' }))
    fireEvent.click(within(tree()).getByRole('button', { name: 'warehouse' }))
    expect(await within(tree()).findByRole('button', { name: 'analytics' })).toBeInTheDocument()
    expect(listTargets).toHaveBeenCalledTimes(1)
  })

  it('asks again for a level that failed', async () => {
    const { listTargets } = setup()
    listTargets.mockRejectedValueOnce(new ApiError(400, 'Could not reach the server'))
    fireEvent.click(await within(tree()).findByRole('button', { name: 'Open warehouse' }))
    expect(await within(tree()).findByRole('alert')).toHaveTextContent('Could not reach the server')
    fireEvent.click(within(tree()).getByRole('button', { name: 'Close warehouse' }))
    fireEvent.click(within(tree()).getByRole('button', { name: 'Open warehouse' }))
    expect(await within(tree()).findByRole('button', { name: 'analytics' })).toBeInTheDocument()
    expect(listTargets).toHaveBeenCalledTimes(2)
  })

  it('opens and closes a node from its own toggle without choosing it', async () => {
    const { listTargets } = setup()
    const toggle = await within(tree()).findByRole('button', { name: 'Open warehouse' })
    fireEvent.click(toggle)
    expect(listTargets).toHaveBeenCalledTimes(1)
    expect(await within(tree()).findByRole('button', { name: 'analytics' })).toBeInTheDocument()
    expect(within(pane()).getByRole('heading', { name: 'Choose a destination' })).toBeInTheDocument()
    fireEvent.click(within(tree()).getByRole('button', { name: 'Close warehouse' }))
    await waitFor(() => expect(within(tree()).queryByRole('button', { name: 'analytics' })).toBeNull())
  })

  it('moves focus past a level that is closing, which is only a picture of it', async () => {
    setup([conn({}), conn({ id: 'z', name: 'zeta' })])
    const first = await within(tree()).findByRole('button', { name: 'warehouse' })
    // What lib/useLeave leaves where a closed level was, for as long as it eases away.
    const picture = document.createElement('div')
    picture.className = 'tree-open leaving'
    picture.inert = true
    picture.innerHTML = '<button type="button" class="tree-name">analytics</button>'
    first.closest('li')!.append(picture)
    first.focus()
    fireEvent.keyDown(first, { key: 'ArrowDown' })
    expect(within(tree()).getByRole('button', { name: 'zeta' })).toHaveFocus()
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
