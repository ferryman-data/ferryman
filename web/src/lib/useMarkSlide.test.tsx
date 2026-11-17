import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render } from '@testing-library/react'
import { useMarkSlide } from './useMarkSlide'

const LINKS = ['a', 'b', 'c', 'd']

function Menu({ current }: { current: string | null }) {
  const nav = useMarkSlide<HTMLElement>(current ?? '')
  return (
    <nav ref={nav}>
      {LINKS.map((k) => (
        <a key={k} data-link={k}>
          {k === current && <span className="nav-mark" />}
          {k}
        </a>
      ))}
    </nav>
  )
}

// jsdom lays nothing out: each link is 36px below the one before it, and the marker sits on its link.
const STEP = 36
const animate = vi.fn()
const rect = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'getBoundingClientRect')

beforeEach(() => {
  animate.mockReset()
  Object.defineProperty(HTMLElement.prototype, 'getBoundingClientRect', {
    configurable: true,
    value(this: HTMLElement) {
      const link = this.closest('[data-link]')
      const top = link ? LINKS.indexOf(link.getAttribute('data-link')!) * STEP : 0
      return { top, bottom: top, left: 0, right: 0, width: 0, height: 0, x: 0, y: top } as DOMRect
    },
  })
  Object.defineProperty(HTMLElement.prototype, 'animate', {
    configurable: true,
    writable: true,
    value: animate,
  })
})

afterEach(() => {
  if (rect) Object.defineProperty(HTMLElement.prototype, 'getBoundingClientRect', rect)
  delete (HTMLElement.prototype as { animate?: unknown }).animate
  vi.unstubAllGlobals()
})

const moved = () => animate.mock.calls.map((c) => c[0][0].transform)

describe('useMarkSlide', () => {
  it('moves nothing when the first marker arrives', () => {
    render(<Menu current="b" />)
    expect(animate).not.toHaveBeenCalled()
  })

  it('slides the marker from the link it was on to the new one', () => {
    const { rerender } = render(<Menu current="a" />)
    rerender(<Menu current="c" />)
    expect(moved()).toEqual([`translateY(${-2 * STEP}px)`])
    rerender(<Menu current="b" />)
    expect(moved()).toEqual([`translateY(${-2 * STEP}px)`, `translateY(${STEP}px)`])
  })

  it('moves nothing when the page changes under the same link', () => {
    const { rerender } = render(<Menu current="b" />)
    rerender(<Menu current="b" />)
    expect(animate).not.toHaveBeenCalled()
  })

  it('lets a marker arrive in place after a page no link marks', () => {
    const { rerender } = render(<Menu current="a" />)
    rerender(<Menu current={null} />)
    rerender(<Menu current="d" />)
    expect(animate).not.toHaveBeenCalled()
  })

  it('moves nothing with reduced motion', () => {
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: query.includes('reduce') }))
    const { rerender } = render(<Menu current="a" />)
    rerender(<Menu current="c" />)
    expect(animate).not.toHaveBeenCalled()
  })
})
