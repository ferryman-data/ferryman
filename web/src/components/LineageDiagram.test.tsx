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
    const figure = column.getByText(
      (_, el) => !!el?.classList.contains('flow-figure') && el.textContent === '1,500 rows in 2 runs',
    )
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

  it("lights a card's path on hover or focus, and quiets the rest", () => {
    draw(tableLineage(pipelines, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
    const node = (text: string) => screen.getByText(text).closest('li')!
    const canvas = document.querySelector('.flow-canvas')!
    expect(canvas).not.toHaveClass('following')
    fireEvent.focus(screen.getByRole('link', { name: 'orders' }))
    expect(canvas).toHaveClass('following')
    expect(node('sales.orders')).toHaveClass('on')
    expect(node('dst.orders')).toHaveClass('on')
    expect(node('sales.refunds')).not.toHaveClass('on')
    const lines = [...document.querySelectorAll('path.flow-line')]
    expect(lines.filter((l) => l.classList.contains('on'))).toHaveLength(2)
    expect(lines.filter((l) => l.classList.contains('quiet'))).toHaveLength(2)
    fireEvent.blur(screen.getByRole('link', { name: 'orders' }))
    expect(node('sales.orders')).not.toHaveClass('on')
    expect(canvas).not.toHaveClass('following')
    fireEvent.mouseEnter(node('dst.refunds'))
    expect(node('refunds')).toHaveClass('on')
  })

  it('places every card and draws every line from the layout, with nothing measured', () => {
    draw(tableLineage(pipelines, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
    const cards = screen.getAllByRole('listitem')
    expect(cards).toHaveLength(6)
    const lefts = new Set(cards.map((c) => c.style.left))
    expect(lefts.size).toBe(3)
    for (const c of cards) {
      expect(c.style.width).not.toBe('')
      expect(c.style.height).toBe('64px')
    }
    for (const l of document.querySelectorAll('path.flow-line'))
      expect(l.getAttribute('d')).toMatch(/^M[\d.]+,/)
  })

  it('cuts a long name on its card and keeps it whole for assistive tech', () => {
    const long = 'a pipeline with a name far too long for one line of its card'
    draw(tableLineage([pipe({ id: 'p', name: long })], 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
    expect(screen.getByRole('link', { name: long })).toHaveClass('flow-name')
  })

  it('marks the lines of a pipeline running now', () => {
    const running = [
      pipe({ id: 'orders', last_run: { id: 'r', status: 'RUNNING', queued_at: null, completed_at: null } }),
      pipe({ id: 'refunds', last_run: { id: 'r', status: 'QUEUED', queued_at: null, completed_at: null } }),
    ]
    draw(tableLineage(running, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
    expect(document.querySelectorAll('path.flow-line.active')).toHaveLength(2)
    expect(screen.getByRole('link', { name: 'orders' }).closest('.flow-card')).toHaveClass('running')
    expect(screen.getByRole('link', { name: 'refunds' }).closest('.flow-card')).not.toHaveClass('running')
  })

  it("outlines a failing pipeline's card, its status in words beside its dot", () => {
    draw(tableLineage(pipelines, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
    const card = (name: string) => screen.getByRole('link', { name }).closest('.flow-card')!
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
    const card = (name: string) => screen.getByRole('link', { name }).closest('.flow-card')!
    expect(card('orders')).not.toHaveClass('held')
    expect(card('refunds')).toHaveClass('held')
    expect(within(card('refunds') as HTMLElement).getByText('Paused')).toBeInTheDocument()
    expect(card('returns')).toHaveClass('held')
    expect(within(card('returns') as HTMLElement).getByText('Disabled')).toBeInTheDocument()
  })

  it("ends each line in an arrowhead the diagram defines, in the line's own kind", () => {
    draw(tableLineage(pipelines, 'wh'), ['Tables read', 'Pipelines', 'Tables written'])
    const lines = [...document.querySelectorAll<SVGPathElement>('path.flow-line')]
    expect(lines).toHaveLength(4)
    for (const line of lines) {
      const id = line.getAttribute('marker-end')!.match(/^url\(#(.+)\)$/)![1]
      const marker = document.getElementById(id)!
      expect(marker.tagName.toLowerCase()).toBe('marker')
      expect(marker).toHaveClass(line.classList.contains('fail') ? 'fail' : 'flow-marker')
    }
    expect(lines.filter((l) => l.classList.contains('fail'))).toHaveLength(2)
  })

  it('draws the lines for sight only', () => {
    draw(connectionLineage(pipelines), ['Read from', 'Written to'])
    expect(document.querySelector('svg.flow-lines')).toHaveAttribute('aria-hidden', 'true')
  })
})
