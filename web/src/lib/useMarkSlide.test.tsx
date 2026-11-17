import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render } from '@testing-library/react'
import { useMarkSlide } from './useMarkSlide'

const LINKS = ['a', 'b', 'c', 'd']

function Menu({ current }: { current: string | null }) {
  const nav = useMarkSlide<HTMLElement>(current ?? '')
  return (
    <nav ref={nav}>
      <span className="nav-mark" />
      {LINKS.map((k) => (
        <a key={k} data-link={k} aria-current={k === current ? 'page' : undefined}>
          {k}
        </a>
      ))}
    </nav>
  )
}

// jsdom lays nothing out: each link is 36px below the one before it, the nav at 0.
const STEP = 36
const rect = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'getBoundingClientRect')
const height = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
// The transition in force each time the marker's layout is read: read only to make a jump instant.
let jumps: string[] = []
let resize: (() => void) | null = null

beforeEach(() => {
  jumps = []
  resize = null
  Object.defineProperty(HTMLElement.prototype, 'getBoundingClientRect', {
    configurable: true,
    value(this: HTMLElement) {
      const k = this.getAttribute('data-link')
      const top = k ? LINKS.indexOf(k) * STEP : 0
      return { top, bottom: top, left: 0, right: 0, width: 0, height: 0, x: 0, y: top } as DOMRect
    },
  })
  Object.defineProperty(HTMLElement.prototype, 'offsetHeight', {
    configurable: true,
    get(this: HTMLElement) {
      if (this.classList.contains('nav-mark')) jumps.push(this.style.transition)
      return 0
    },
  })
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(cb: () => void) {
        resize = cb
      }
      observe() {}
      disconnect() {}
    },
  )
})

afterEach(() => {
  if (rect) Object.defineProperty(HTMLElement.prototype, 'getBoundingClientRect', rect)
  if (height) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', height)
  vi.unstubAllGlobals()
})

const mark = (c: HTMLElement) => c.querySelector<HTMLElement>('.nav-mark')!

describe('useMarkSlide', () => {
  it('puts the first marker on the page link at once', () => {
    const { container } = render(<Menu current="b" />)
    expect(mark(container).style.transform).toBe(`translateY(${STEP}px)`)
    expect(mark(container).hidden).toBe(false)
    expect(jumps).toEqual(['none'])
    expect(mark(container).style.transition).toBe('')
  })

  it('moves the marker to the new page link by its transition', () => {
    const { container, rerender } = render(<Menu current="a" />)
    rerender(<Menu current="c" />)
    expect(mark(container).style.transform).toBe(`translateY(${2 * STEP}px)`)
    expect(jumps).toEqual(['none'])
  })

  it('leaves the marker where it is when the page changes under the same link', () => {
    const { container, rerender } = render(<Menu current="b" />)
    rerender(<Menu current="b" />)
    expect(mark(container).style.transform).toBe(`translateY(${STEP}px)`)
    expect(jumps).toEqual(['none'])
  })

  it('hides the marker on a page no link marks, and puts it back at once', () => {
    const { container, rerender } = render(<Menu current="a" />)
    rerender(<Menu current={null} />)
    expect(mark(container).hidden).toBe(true)
    rerender(<Menu current="d" />)
    expect(mark(container).hidden).toBe(false)
    expect(mark(container).style.transform).toBe(`translateY(${3 * STEP}px)`)
    expect(jumps).toEqual(['none', 'none'])
  })

  it('places the marker at once after a resize', () => {
    render(<Menu current="c" />)
    resize!()
    expect(jumps).toEqual(['none', 'none'])
  })
})
