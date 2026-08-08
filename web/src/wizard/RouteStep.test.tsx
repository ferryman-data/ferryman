import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import RouteStep from './RouteStep'
import type { Connection } from '../api/client'

const sourceConns = [{ id: 's1', name: 'pg-src', connector: 'postgres' }] as Connection[]
const destConns = [{ id: 'd1', name: 'pg-dst', connector: 'postgres' }] as Connection[]

function setup(over: Partial<Parameters<typeof RouteStep>[0]> = {}) {
  const props = {
    sourceConns,
    destConns,
    sourceConnId: '',
    destConnId: '',
    stream: '',
    streams: [] as string[],
    columns: {} as Record<string, string>,
    onSelectSource: vi.fn(),
    onSelectStream: vi.fn(),
    onSelectDest: vi.fn(),
    ...over,
  }
  render(<RouteStep {...props} />)
  return props
}

const labelled = (text: string) =>
  [...document.querySelectorAll('label')]
    .find((l) => l.textContent?.startsWith(text))
    ?.querySelector('button[role=combobox]') as HTMLElement | undefined

async function chooseIn(labelText: string, optionText: string) {
  fireEvent.click(labelled(labelText) as HTMLElement)
  await waitFor(() => expect(document.querySelectorAll('[role=option]').length).toBeGreaterThan(0))
  const opt = [...document.querySelectorAll<HTMLElement>('[role=option]')].find(
    (o) => o.textContent === optionText,
  )
  fireEvent.click(opt as HTMLElement)
}

describe('RouteStep progressive disclosure', () => {
  it('shows only the source picker before anything is chosen', () => {
    setup()
    expect(labelled('Source connection')).toBeTruthy()
    // Nothing to pick a table from, and no destination until a table is chosen.
    expect(labelled('Table / stream')).toBeFalsy()
    expect(labelled('Destination connection')).toBeFalsy()
  })

  it('reveals the table picker once streams have loaded', () => {
    setup({ sourceConnId: 's1', streams: ['orders', 'customers'] })
    expect(labelled('Table / stream')).toBeTruthy()
    expect(labelled('Destination connection')).toBeFalsy()
  })

  it('reveals the destination only once a table is picked', () => {
    setup({ sourceConnId: 's1', streams: ['orders'], stream: 'orders' })
    expect(labelled('Destination connection')).toBeTruthy()
    expect(screen.getByText(/Target table = source table \(orders\)/)).toBeInTheDocument()
  })
})

describe('RouteStep selection', () => {
  it('reports the source connection by id', async () => {
    const p = setup()
    await chooseIn('Source connection', 'pg-src (postgres)')
    expect(p.onSelectSource).toHaveBeenCalledWith('s1')
  })

  it('reports the chosen stream', async () => {
    const p = setup({ sourceConnId: 's1', streams: ['orders', 'customers'] })
    await chooseIn('Table / stream', 'customers')
    expect(p.onSelectStream).toHaveBeenCalledWith('customers')
  })

  it('reports the destination connection by id', async () => {
    const p = setup({ sourceConnId: 's1', streams: ['orders'], stream: 'orders' })
    await chooseIn('Destination connection', 'pg-dst (postgres)')
    expect(p.onSelectDest).toHaveBeenCalledWith('d1')
  })

  it('renders the discovered columns', () => {
    setup({ sourceConnId: 's1', streams: ['orders'], stream: 'orders', columns: { id: 'integer' } })
    expect(screen.getByText('id')).toBeInTheDocument()
    expect(screen.getByText('integer')).toBeInTheDocument()
  })
})
