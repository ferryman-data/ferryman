import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import StageProgress from './StageProgress'

describe('StageProgress', () => {
  it.each([
    ['QUEUED', 1, 'Queued'],
    ['CLAIMED', 2, 'Claimed'],
    ['RUNNING', 3, 'Running'],
    ['STAGED', 4, 'Staged'],
    ['MERGING', 5, 'Merging'],
  ])('shows %s as step %i of 5', (status, step, label) => {
    render(<StageProgress status={status} />)
    const bar = screen.getByRole('progressbar')
    expect(bar).toHaveAttribute('aria-valuenow', String(step))
    expect(bar).toHaveAttribute('aria-valuemin', '1')
    expect(bar).toHaveAttribute('aria-valuemax', '5')
    expect(bar).toHaveAttribute('aria-valuetext', `${label}, step ${step} of 5`)
  })

  it('marks earlier steps done, the current one on, and later ones not yet reached', () => {
    const { container } = render(<StageProgress status="STAGED" />)
    const segments = [...container.querySelectorAll('.stage-seg')].map((s) => s.className)
    expect(segments).toEqual([
      'stage-seg done',
      'stage-seg done',
      'stage-seg done',
      'stage-seg on',
      'stage-seg',
    ])
  })

  it.each(['SUCCEEDED', 'FAILED', 'CONFIG_ERROR', 'CANCELLED', 'SOMETHING_NEW'])(
    'renders nothing for %s: it is not in flight',
    (status) => {
      const { container } = render(<StageProgress status={status} />)
      expect(container).toBeEmptyDOMElement()
    },
  )
})
