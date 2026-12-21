import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ChartsSkeleton } from './PipelineDetailSkeleton'

describe('ChartsSkeleton', () => {
  it('holds the share card and three chart cards, and says in words that charts are loading', () => {
    const { container } = render(<ChartsSkeleton />)
    expect(container.querySelectorAll('.share-card')).toHaveLength(1)
    expect(container.querySelectorAll('.chart-grid .chart-card')).toHaveLength(3)
    // The card's title stands above it (the loaded one, or a bar): the words are said here, once,
    // or a reader would hear nothing while the charts' code arrives.
    expect(screen.getAllByText('Loading charts…')).toHaveLength(1)
    expect(screen.queryByRole('heading')).toBeNull()
  })

  it('holds no line for a table: a chart card ends at its plot', () => {
    const { container } = render(<ChartsSkeleton />)
    for (const card of container.querySelectorAll('.chart-grid .chart-card'))
      expect(card.lastElementChild).toHaveClass('sk-plot')
  })
})
