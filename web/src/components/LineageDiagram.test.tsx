import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import type { FlowPipeline } from '../api/client'
import { connectionLineage, tableLineage, type Lineage } from '../lib/dataFlow'
import LineageDiagram from './LineageDiagram'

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

const pipelines = [
  pipe({ id: 'orders' }),
  pipe({
    id: 'refunds',
    rows: 0,
    last_run: { id: 'r', status: 'FAILED', queued_at: null, completed_at: null },
  }),
]

function draw(lineage: Lineage, heads: string[], onOpenConnection = vi.fn()) {
  render(
    <MemoryRouter initialEntries={['/flow']}>
      <Routes>
        <Route
          path="/flow"
          element={<LineageDiagram lineage={lineage} heads={heads} onOpenConnection={onOpenConnection} />}
        />
        <Route path="/pipelines/:id" element={<h1>Pipeline page</h1>} />
      </Routes>
    </MemoryRouter>,
  )
  return onOpenConnection
}

describe('LineageDiagram', () => {
  it('lists each column under its heading', () => {
    draw(connectionLineage(pipelines), ['Read from', 'Written to'])
    expect(within(screen.getByRole('list', { name: 'Read from' })).getAllByRole('listitem')).toHaveLength(1)
    expect(
      within(screen.getByRole('list', { name: 'Written to' })).getByText('Warehouse'),
    ).toBeInTheDocument()
  })

  it('makes each connection a button that says what its card shows, and opens it', () => {
    const open = draw(connectionLineage(pipelines), ['Read from', 'Written to'])
    const sales = screen.getByRole('button', {
      name: 'Sales DB: 2 pipelines read from it, 1 failing, 1,500 rows. Show its tables',
    })
    expect(within(sales).getByText('1 failing')).toHaveClass('pill', 'fail')
    expect(sales).toHaveClass('fail')
    fireEvent.click(sales)
    expect(open).toHaveBeenLastCalledWith('src')
    fireEvent.click(screen.getByRole('button', { name: /^Warehouse: 2 pipelines write to it/ }))
    expect(open).toHaveBeenLastCalledWith('wh')
  })

  it('shows each pipeline with its status in words and its rows, its name a link to its page', () => {
    draw(tableLineage(pipelines, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
    const column = within(screen.getByRole('list', { name: 'Pipelines' }))
    expect(column.getByText('Failed')).toBeInTheDocument()
    expect(column.getByText('1,500 rows in 2 runs')).toBeInTheDocument()
    expect(column.getByRole('link', { name: 'refunds' })).toHaveAttribute('href', '/pipelines/refunds')
    // The whole card opens it.
    fireEvent.click(column.getByText('1,500 rows in 2 runs'))
    expect(screen.getByRole('heading', { name: 'Pipeline page' })).toBeInTheDocument()
  })

  it('shows tables as text: neither a link nor a button', () => {
    draw(tableLineage(pipelines, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
    const read = within(screen.getByRole('list', { name: 'Tables read' }))
    expect(read.getByText('sales.orders')).toBeInTheDocument()
    expect(read.queryByRole('link')).toBeNull()
    expect(read.queryByRole('button')).toBeNull()
  })

  it("lights a card's path on hover or focus, and only its path", () => {
    draw(tableLineage(pipelines, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
    const card = (text: string) => screen.getByText(text).closest('.lineage-card')!
    fireEvent.focus(screen.getByRole('link', { name: 'orders' }))
    expect(card('sales.orders')).toHaveClass('on')
    expect(card('dst.orders')).toHaveClass('on')
    expect(card('sales.refunds')).not.toHaveClass('on')
    fireEvent.blur(screen.getByRole('link', { name: 'orders' }))
    expect(card('sales.orders')).not.toHaveClass('on')
    fireEvent.mouseEnter(card('dst.refunds').parentElement!)
    expect(card('refunds')).toHaveClass('on')
  })

  it('redraws its lines when any card changes size, not only the whole diagram', () => {
    const observed: Element[] = []
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe(el: Element) {
          observed.push(el)
        }
        disconnect() {}
      },
    )
    try {
      draw(tableLineage(pipelines, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
      const cards = screen.getAllByRole('listitem')
      expect(cards).toHaveLength(6)
      for (const card of cards) expect(observed).toContain(card)
      expect(observed).toContain(document.querySelector('.lineage'))
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('draws the lines for sight only', () => {
    draw(connectionLineage(pipelines), ['Read from', 'Written to'])
    expect(document.querySelector('svg.lineage-lines')).toHaveAttribute('aria-hidden', 'true')
  })
})
