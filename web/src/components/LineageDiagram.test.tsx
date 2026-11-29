import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { FlowPipeline } from '../api/client'
import { connectionLineage, tableLineage, type Lineage } from '../lib/dataFlow'
import { signInAs } from '../test/signIn'
import LineageDiagram from './LineageDiagram'

beforeEach(() => signInAs('ADMIN'))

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
    const figure = column.getByText((_, el) => el?.textContent === '1,500 rows in 2 runs')
    // #517: only the numbers are in the mono face; "rows in … runs" are words.
    expect([...figure.querySelectorAll('.mono')].map((el) => el.textContent)).toEqual(['1,500', '2'])
    expect(figure).not.toHaveClass('mono')
    expect(column.getByRole('link', { name: 'refunds' })).toHaveAttribute('href', '/pipelines/refunds')
    // The whole card opens it.
    fireEvent.click(figure)
    expect(screen.getByRole('heading', { name: 'Pipeline page' })).toBeInTheDocument()
  })

  it('names the job that runs a pipeline, a link for someone who may view jobs', () => {
    const inJob = [pipe({ id: 'orders', job: { id: 'j1', name: 'nightly' } }), pipe({ id: 'refunds' })]
    draw(tableLineage(inJob, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
    expect(screen.getByRole('link', { name: 'nightly' })).toHaveAttribute('href', '/jobs/j1')
    expect(screen.getAllByText(/in job/)).toHaveLength(1)
    cleanup()
    signInAs(['pipelines:view', 'runs:view'])
    draw(tableLineage(inJob, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
    expect(screen.getByText('in job nightly')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'nightly' })).toBeNull()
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

  it("outlines a failing pipeline's card, its status in words beside its dot", () => {
    draw(tableLineage(pipelines, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
    const card = (name: string) => screen.getByRole('link', { name }).closest('.lineage-card')!
    expect(card('orders')).not.toHaveClass('fail')
    expect(within(card('orders') as HTMLElement).getByText('Succeeded')).toHaveClass('pill', 'ok')
    expect(card('refunds')).toHaveClass('fail')
    expect(within(card('refunds') as HTMLElement).getByText('Failed')).toBeInTheDocument()
  })

  it('marks a paused or disabled pipeline as held, and no other', () => {
    const held = [
      pipe({ id: 'orders' }),
      pipe({ id: 'refunds', status: 'PAUSED' }),
      pipe({ id: 'returns', status: 'DISABLED' }),
    ]
    draw(tableLineage(held, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
    const card = (name: string) => screen.getByRole('link', { name }).closest('.lineage-card')!
    expect(card('orders')).not.toHaveClass('held')
    expect(card('refunds')).toHaveClass('held')
    expect(within(card('refunds') as HTMLElement).getByText('Paused')).toBeInTheDocument()
    expect(card('returns')).toHaveClass('held')
    expect(within(card('returns') as HTMLElement).getByText('Disabled')).toBeInTheDocument()
  })

  it("ends each line in an arrowhead the diagram defines, in the line's own kind", () => {
    const box = { left: 0, top: 0, right: 100, bottom: 40, width: 100, height: 40, x: 0, y: 0 }
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue({ ...box, toJSON: () => box })
    vi.stubGlobal('requestAnimationFrame', (run: () => void) => {
      run()
      return 0
    })
    try {
      draw(tableLineage(pipelines, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
      const lines = [...document.querySelectorAll<SVGPathElement>('path.lineage-link')]
      expect(lines).toHaveLength(4)
      for (const line of lines) {
        const id = line.getAttribute('marker-end')!.match(/^url\(#(.+)\)$/)![1]
        const marker = document.getElementById(id)!
        expect(marker.tagName.toLowerCase()).toBe('marker')
        expect(marker).toHaveClass(line.classList.contains('fail') ? 'fail' : 'lineage-marker')
      }
      expect(lines.filter((l) => l.classList.contains('fail'))).toHaveLength(2)
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('draws the lines for sight only', () => {
    draw(connectionLineage(pipelines), ['Read from', 'Written to'])
    expect(document.querySelector('svg.lineage-lines')).toHaveAttribute('aria-hidden', 'true')
  })
})
