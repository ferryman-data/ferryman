import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { RunStats } from '../api/client'
import RecordTotals from './RecordTotals'

const stats = (over: Partial<RunStats> = {}): RunStats => ({
  succeeded_runs: 1,
  records_read: 1200,
  records_inserted: 7,
  records_updated: 1193,
  records_deleted: 4,
  counted_since: null,
  changes_counted_since: '2026-10-01T10:00:00Z',
  ...over,
})

const cells = (container: HTMLElement) =>
  [...container.querySelectorAll('.cell')].map((c) => [
    c.querySelector('.k')?.textContent,
    c.querySelector('.n')?.textContent,
    c.querySelector('.sub')?.textContent,
  ])

describe('RecordTotals', () => {
  it('shows the four totals, with where the change counts start', () => {
    const { container } = render(<RecordTotals stats={stats()} />)
    const [read, ...changes] = cells(container)
    expect(read).toEqual(['Records read', '1,200', '1 successful run'])
    expect(changes.map(([k, n]) => [k, n])).toEqual([
      ['Inserted', '7'],
      ['Updated', '1,193'],
      ['Deleted', '4'],
    ])
    for (const [, , sub] of changes) expect(sub).toMatch(/^since /)
  })

  it('says which run the totals start from, since older runs may have been purged', () => {
    const { container } = render(<RecordTotals stats={stats({ counted_since: '2026-07-26T09:00:00Z' })} />)
    expect(cells(container)[0][2]).toMatch(/^1 successful run since Jul 26, /)
  })

  it('shows dashes, and why once, before any run has succeeded: a zero would read as a count', () => {
    const none = stats({
      succeeded_runs: 0,
      records_read: 0,
      records_inserted: 0,
      records_updated: 0,
      records_deleted: 0,
      changes_counted_since: null,
    })
    const { container } = render(<RecordTotals stats={none} />)
    expect(cells(container)).toEqual([
      ['Records read', '—', 'no successful run yet'],
      ['Inserted', '—', ''],
      ['Updated', '—', ''],
      ['Deleted', '—', ''],
    ])
  })

  it('says the change counts are not recorded yet when every run predates them', () => {
    const { container } = render(<RecordTotals stats={stats({ changes_counted_since: null })} />)
    expect(cells(container)[1][2]).toBe('not recorded yet')
  })

  it('shows bars, not zeros, while the stats load', () => {
    const { container } = render(<RecordTotals stats={null} />)
    expect(container.querySelectorAll('.cell.busy')).toHaveLength(4)
    expect(cells(container).map(([, n]) => n)).toEqual(['Loading…', 'Loading…', 'Loading…', 'Loading…'])
  })

  it('shows dashes and says "not loaded" once the stats failed to load', () => {
    const { container } = render(<RecordTotals stats={null} failed />)
    expect(container.querySelectorAll('.cell.busy')).toHaveLength(0)
    expect(cells(container).map(([, n, sub]) => [n, sub])).toEqual(Array(4).fill(['—', 'not loaded']))
  })
})
