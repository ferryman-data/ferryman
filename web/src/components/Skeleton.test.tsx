import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import PageState from './PageState'
import { SkeletonBlock, SkeletonRows } from './Skeleton'

describe('SkeletonRows', () => {
  const table = () =>
    render(
      <table>
        <thead>
          <tr>
            <th>Name</th>
            <th className="opt-col">Route</th>
            <th className="num wide-col">Read</th>
            <th className="actions-cell" />
          </tr>
        </thead>
        <tbody>
          <SkeletonRows rows={3} />
        </tbody>
      </table>,
    )

  it("fills the table with rows of the header's own columns, and says once that it is loading", () => {
    table()
    const rows = document.querySelectorAll('tbody tr')
    expect(rows).toHaveLength(3)
    for (const row of rows) expect(row.children).toHaveLength(4)
    expect(screen.getAllByText('Loading…')).toHaveLength(1)
  })

  it("puts each cell in its heading's tier, so it hides where the real cell would", () => {
    table()
    const cells = [...document.querySelector('tbody tr')!.children]
    expect(cells.map((td) => td.className)).toEqual(['', 'opt-col', 'wide-col', 'actions-cell'])
  })
})

describe('SkeletonBlock', () => {
  it('says what is loading in words, beside its bars', () => {
    render(<SkeletonBlock lines={4} label="Loading charts…" />)
    expect(screen.getByText('Loading charts…')).toBeInTheDocument()
    expect(document.querySelectorAll('.skeleton')).toHaveLength(4)
  })
})

describe('PageState', () => {
  it('puts the bars of a page with no shape of its own in a card, never on the page', () => {
    const { container } = render(
      <MemoryRouter>
        <PageState section={{ label: 'Jobs', to: '/jobs' }} error={null} />
      </MemoryRouter>,
    )
    expect(container.querySelector('.card > .skeleton-block')).not.toBeNull()
  })
})
