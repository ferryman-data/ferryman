import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { SkeletonBlock, SkeletonRows } from './Skeleton'

describe('SkeletonRows', () => {
  it('fills the table with rows of its own columns, and says once that it is loading', () => {
    render(
      <table>
        <tbody>
          <SkeletonRows columns={4} rows={3} />
        </tbody>
      </table>,
    )
    const rows = document.querySelectorAll('tbody tr')
    expect(rows).toHaveLength(3)
    for (const row of rows) expect(row.children).toHaveLength(4)
    expect(screen.getAllByText('Loading…')).toHaveLength(1)
  })
})

describe('SkeletonBlock', () => {
  it('says what is loading in words, beside its bars', () => {
    render(<SkeletonBlock lines={4} label="Loading charts…" />)
    expect(screen.getByText('Loading charts…')).toBeInTheDocument()
    expect(document.querySelectorAll('.skeleton')).toHaveLength(4)
  })
})
