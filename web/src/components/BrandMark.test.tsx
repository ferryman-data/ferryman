import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import BrandMark from './BrandMark'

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
