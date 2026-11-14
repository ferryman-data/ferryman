import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import RouteStep from './RouteStep'
import type { Connection, ConnectorCatalogEntry } from '../api/client'

const sourceConns = [{ id: 's1', name: 'pg-src', connector: 'postgres', usable: true }] as Connection[]
const destConns = [{ id: 'd1', name: 'pg-dst', connector: 'postgres', usable: true }] as Connection[]
const connectors = [
  { name: 'postgres', display_name: 'PostgreSQL', role: 'source' },
] as ConnectorCatalogEntry[]

function setup(over: Partial<Parameters<typeof RouteStep>[0]> = {}) {
  const props = {
    sourceConns,
    destConns,
    connectors,
    catalogReady: true,
    sourceConnId: '',
    destConnId: '',
    namespace: '',
    namespaceLocked: false,
    namespaces: null as string[] | null,
    stream: '',
    streams: null as string[] | null,
    streamsError: null as string | null,
    taken: {} as Record<string, { id: string; name: string }>,
    onSelectSource: vi.fn(),
    onSelectNamespace: vi.fn(),
    onSelectStream: vi.fn(),
    onSelectDest: vi.fn(),
    target: null as Parameters<typeof RouteStep>[0]['target'],
    ...over,
  }
  render(<RouteStep {...props} />)
  return props
}

const labeled = (text: string) =>
  [...document.querySelectorAll('label')]
    .find((l) => l.textContent?.startsWith(text))
    ?.querySelector('button[role=combobox]') as HTMLElement | undefined

async function chooseIn(labelText: string, optionText: string) {
  fireEvent.click(labeled(labelText) as HTMLElement)
  await waitFor(() => expect(document.querySelectorAll('[role=option]').length).toBeGreaterThan(0))
  const opt = [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
    (o) => o.textContent === optionText,
  )
  fireEvent.click(opt as HTMLElement)
}

describe('RouteStep progressive disclosure', () => {
  it('shows only the source picker before anything is chosen', () => {
    setup()
    expect(labeled('Source connection')).toBeTruthy()
    // Nothing to pick a table from, and no destination until a table is chosen.
    expect(labeled('Table / stream')).toBeFalsy()
    expect(labeled('Destination connection')).toBeFalsy()
  })

  it('reveals the table picker once streams have loaded', () => {
    setup({ sourceConnId: 's1', streams: ['orders', 'customers'] })
    expect(labeled('Table / stream')).toBeTruthy()
    expect(labeled('Destination connection')).toBeFalsy()
  })

  it('says it is loading the tables until they arrive', () => {
    setup({ sourceConnId: 's1' })
    // In the select itself, which can't be opened until the tables are there.
    const select = screen.getByRole('combobox', { name: 'Table / stream' })
    expect(select).toHaveTextContent('Loading tables…')
    expect(select).toBeDisabled()
    expect(select).toHaveAttribute('aria-busy', 'true')
  })

  it('says the connections are loading while either list behind the picker is', () => {
    setup({ connectionsLoading: true })
    const select = screen.getByRole('combobox', { name: 'Source connection' })
    expect(select).toHaveTextContent('Loading connections…')
    expect(select).toBeDisabled()
  })

  it('stops saying so when the catalog failed, and stays closed', () => {
    setup({ catalogReady: false, connectionsLoading: false })
    const select = screen.getByRole('combobox', { name: 'Source connection' })
    expect(select).toHaveTextContent('Select a connection…')
    expect(select).toBeDisabled()
    expect(select).not.toHaveAttribute('aria-busy')
  })

  it('says the schemas are loading while there is none to show', () => {
    setup({ sourceConnId: 's1', namespaceLabel: 'Schema', namespacesLoading: true })
    const select = screen.getByRole('combobox', { name: 'Schema' })
    expect(select).toHaveTextContent('Loading schemas…')
    expect(select).toBeDisabled()
  })

  it('keeps a schema already chosen readable while the others load', () => {
    setup({ sourceConnId: 's1', namespaceLabel: 'Schema', namespace: 'public', namespacesLoading: true })
    const select = screen.getByRole('combobox', { name: 'Schema' })
    expect(select).toHaveTextContent('public')
    expect(select).toBeEnabled()
  })

  it('says when there is nothing to read, rather than showing nothing', () => {
    setup({ sourceConnId: 's1', streams: [] })
    expect(screen.getByText('Nothing to read in this connection.')).toBeInTheDocument()
    expect(screen.queryByText('Loading tables…')).not.toBeInTheDocument()
    expect(labeled('Table / stream')).toBeFalsy()
  })

  it('offers another namespace when the chosen one is empty', () => {
    setup({
      sourceConnId: 's1',
      namespaceLabel: 'Container',
      namespaces: ['wism'],
      namespace: 'wism',
      streams: [],
    })
    expect(
      screen.getByText('Nothing to read in this container. Choose another container.'),
    ).toBeInTheDocument()
  })

  it('offers no other namespace when the connection sets it', () => {
    setup({
      sourceConnId: 's1',
      namespaceLabel: 'Container',
      namespace: 'wism',
      namespaceLocked: true,
      streams: [],
    })
    expect(screen.getByText('Nothing to read in this container.')).toBeInTheDocument()
  })

  it('lists no tables before a namespace is chosen, and shows no loading for them', () => {
    setup({ sourceConnId: 's1', namespaceLabel: 'Container', namespaces: ['wism'] })
    expect(screen.queryByText('Loading tables…')).not.toBeInTheDocument()
  })

  it('leaves a failed listing to the page error', () => {
    setup({ sourceConnId: 's1', streamsError: 'Azure Storage refused the request' })
    expect(screen.queryByText('Loading tables…')).not.toBeInTheDocument()
    expect(screen.queryByText(/Nothing to read/)).not.toBeInTheDocument()
  })

  it('reveals the destination only once a table is picked', () => {
    setup({ sourceConnId: 's1', streams: ['orders'], stream: 'orders' })
    expect(labeled('Destination connection')).toBeTruthy()
    expect(screen.getByText(/Target table = source table \(orders\)/)).toBeInTheDocument()
  })
})

describe('RouteStep selection', () => {
  it('reports the source connection by id', async () => {
    const p = setup()
    await chooseIn('Source connection', 'pg-src (PostgreSQL)')
    expect(p.onSelectSource).toHaveBeenCalledWith('s1')
  })

  it('reports the chosen stream', async () => {
    const p = setup({ sourceConnId: 's1', streams: ['orders', 'customers'] })
    await chooseIn('Table / stream', 'customers')
    expect(p.onSelectStream).toHaveBeenCalledWith('customers')
  })

  it('reports the destination connection by id', async () => {
    const p = setup({ sourceConnId: 's1', streams: ['orders'], stream: 'orders' })
    await chooseIn('Destination connection', 'pg-dst (PostgreSQL)')
    expect(p.onSelectDest).toHaveBeenCalledWith('d1')
  })

  // The table's columns are the next step, beside its key; listed here too, they were shown twice.
  it('does not list the columns', () => {
    setup({ sourceConnId: 's1', streams: ['orders'], stream: 'orders' })
    expect(screen.queryByRole('table')).toBeNull()
  })
})

describe('RouteStep namespace', () => {
  it('has no selector when the source has none', () => {
    setup({ sourceConnId: 's1', streams: ['orders'] })
    expect(labeled('Schema')).toBeUndefined()
  })

  it("shows the connector's word for it once a source is picked, not before", () => {
    setup({ namespaceLabel: 'Database' })
    expect(labeled('Database')).toBeUndefined()
  })

  it('offers the namespaces and reports the one chosen', async () => {
    const props = setup({ sourceConnId: 's1', namespaceLabel: 'Schema', namespaces: ['archive', 'sales'] })

    await chooseIn('Schema', 'sales')

    expect(props.onSelectNamespace).toHaveBeenCalledWith('sales')
  })

  it('locks the selector to the value the connection sets', () => {
    setup({
      sourceConnId: 's1',
      namespaceLabel: 'Schema',
      namespace: 'sales',
      namespaceLocked: true,
      namespaces: null,
      streams: ['orders'],
    })
    const trigger = labeled('Schema') as HTMLButtonElement
    expect(trigger.disabled).toBe(true)
    expect(trigger.textContent).toContain('sales')
  })

  it('shows a restored choice while the list is still loading', () => {
    setup({ sourceConnId: 's1', namespaceLabel: 'Schema', namespace: 'sales', namespaces: null })
    expect((labeled('Schema') as HTMLButtonElement).textContent).toContain('sales')
  })

  it('puts the selector between the source and the tables', () => {
    setup({ sourceConnId: 's1', namespaceLabel: 'Schema', namespaces: ['sales'], streams: ['orders'] })
    const labels = [...document.querySelectorAll('label')].map((l) => l.textContent ?? '')
    const at = (t: string) => labels.findIndex((l) => l.startsWith(t))
    expect(at('Source connection')).toBeLessThan(at('Schema'))
    expect(at('Schema')).toBeLessThan(at('Table / stream'))
  })

  it('disables a table that has a pipeline and names it', () => {
    const props = setup({
      sourceConnId: 's1',
      streams: ['items', 'orders'],
      taken: { orders: { id: 'p1', name: 'sales-orders' } },
    })

    fireEvent.click(labeled('Table / stream') as HTMLElement)
    const orders = [...document.querySelectorAll<HTMLElement>('[role=option]')].find((o) =>
      o.textContent?.startsWith('orders'),
    ) as HTMLElement

    expect(orders.getAttribute('aria-disabled')).toBe('true')
    expect(orders.textContent).toContain('Pipeline already configured: sales-orders')
    fireEvent.click(orders)
    expect(props.onSelectStream).not.toHaveBeenCalled()
  })

  it('is not fooled by a table named like an object property', () => {
    setup({ sourceConnId: 's1', streams: ['constructor', 'toString'], taken: {} })
    fireEvent.click(labeled('Table / stream') as HTMLElement)
    const disabled = document.querySelectorAll('[role=option][aria-disabled=true]')
    expect(disabled.length).toBe(0)
  })
})

describe('RouteStep connection access', () => {
  it('lists a connection the user may not use, disabled with the reason', async () => {
    const onSelectSource = vi.fn()
    setup({
      sourceConns: [
        ...sourceConns,
        { id: 's2', name: 'finance', connector: 'postgres', usable: false } as Connection,
      ],
      onSelectSource,
    })
    fireEvent.click(labeled('Source connection') as HTMLElement)
    const option = await screen.findByRole('option', { name: /finance/ })
    expect(option).toHaveAttribute('aria-disabled', 'true')
    expect(option).toHaveTextContent('No access: restricted to other roles')
    fireEvent.click(option)
    expect(onSelectSource).not.toHaveBeenCalled()
  })
})

describe('RouteStep before the connector catalog answers', () => {
  it("offers neither end: what choosing one asks for is the catalog's answer", () => {
    // Only the source waited. A destination picked first was loaded as a connector that
    // declares nothing: no taken tables and no schemas, and nothing asked again later (#280).
    setup({ catalogReady: false, sourceConnId: 's1', stream: 'orders' })
    expect(labeled('Source connection')).toBeDisabled()
    expect(labeled('Destination connection')).toBeDisabled()
  })
})
