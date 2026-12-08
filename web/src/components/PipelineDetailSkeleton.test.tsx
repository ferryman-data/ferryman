import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ChartsSkeleton } from './PipelineDetailSkeleton'

describe('ChartsSkeleton', () => {
  it('holds the share card and three chart cards, and says in words that charts are loading', () => {
    const { container } = render(<ChartsSkeleton />)
    expect(container.querySelectorAll('.share-card')).toHaveLength(1)
    expect(container.querySelectorAll('.chart-grid .chart-card')).toHaveLength(3)
    // Without its own heading (the loaded one stands above it) the words stand alone: this is
    // the fallback while the charts' code arrives, and a reader would otherwise hear nothing.
    expect(screen.getByText('Loading charts…')).toBeInTheDocument()
    expect(screen.queryByRole('heading')).toBeNull()
  })

  it('heads itself with a bar, named by the same words, when the count is not known yet', () => {
    render(<ChartsSkeleton heading />)
    expect(screen.getByRole('heading', { level: 2, name: 'Loading charts…' })).toBeInTheDocument()
    expect(screen.getAllByText('Loading charts…')).toHaveLength(1)
  })
})
