import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import BrandMark, { BrandLogo } from './BrandMark'

const mark = (size: number) => render(<BrandMark size={size} />).container.querySelector('svg')!

describe('BrandMark', () => {
  it('is decorative and sized as asked', () => {
    const svg = mark(20)
    expect(svg).toHaveAttribute('aria-hidden', 'true')
    expect(svg).toHaveAttribute('width', '20')
    expect(svg).toHaveAttribute('height', '20')
    expect(svg).toHaveClass('brand-mark')
  })

  it('colors the arc, the figure and the water by the brand tokens, so it follows the theme', () => {
    const fills = [...mark(48).querySelectorAll('path')].map((p) => p.getAttribute('fill'))
    expect(fills).toEqual(['var(--brand-arc)', 'var(--brand-ink)', 'var(--brand-water)'])
  })

  it('keeps a class it is given beside its own', () => {
    expect(render(<BrandMark size={48} className="glyph" />).container.querySelector('svg')).toHaveClass(
      'brand-mark',
      'glyph',
    )
  })
})

describe('BrandLogo', () => {
  it('draws the mark and the word in the brand tokens, hidden from assistive tech', () => {
    const svg = render(<BrandLogo />).container.querySelector('svg')!
    expect(svg).toHaveAttribute('aria-hidden', 'true')
    expect(svg).toHaveClass('brand-logo')
    const paths = [...svg.querySelectorAll('path')]
    expect(paths.map((p) => p.getAttribute('fill'))).toEqual([
      'var(--brand-arc)',
      'var(--brand-ink)',
      'var(--brand-water)',
    ])
    // The ink path holds the figure and the word: longer than the mark's own.
    const mark = render(<BrandMark size={48} />).container.querySelectorAll('path')[1]
    expect(paths[1].getAttribute('d')!.length).toBeGreaterThan(mark.getAttribute('d')!.length)
  })
})
