import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render } from '@testing-library/react'
import { useRowSlide } from './useRowSlide'

function Rows({ keys }: { keys: string[] }) {
  const body = useRowSlide(keys)
  return (
    <table>
      <tbody ref={body}>
        {keys.map((k) => (
          <tr key={k} data-row={k}>
            <td>{k}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

// jsdom lays nothing out: each row is 40px below the one before it.
const ROW = 40
const animate = vi.fn()
const offsetTop = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetTop')

beforeEach(() => {
  animate.mockReset()
  Object.defineProperty(HTMLElement.prototype, 'offsetTop', {
    configurable: true,
    get(this: HTMLElement) {
      return this.parentElement ? [...this.parentElement.children].indexOf(this) * ROW : 0
    },
  })
  Object.defineProperty(HTMLElement.prototype, 'animate', {
    configurable: true,
    writable: true,
    value: animate,
  })
})

afterEach(() => {
  if (offsetTop) Object.defineProperty(HTMLElement.prototype, 'offsetTop', offsetTop)
  delete (HTMLElement.prototype as { animate?: unknown }).animate
  vi.unstubAllGlobals()
})

const moves = () =>
  animate.mock.contexts.map((row, i) => [
    (row as HTMLElement).dataset.row,
    animate.mock.calls[i][0][0].transform ?? 'fade',
  ])

describe('useRowSlide', () => {
  it('moves nothing when the first rows arrive', () => {
    render(<Rows keys={['a', 'b', 'c']} />)
    expect(animate).not.toHaveBeenCalled()
  })

  it('slides each row that moved from where it was, and leaves the others', () => {
    const { rerender } = render(<Rows keys={['a', 'b', 'c']} />)
    rerender(<Rows keys={['c', 'b', 'a']} />)
    expect(moves()).toEqual([
      ['c', `translateY(${2 * ROW}px)`],
      ['a', `translateY(${-2 * ROW}px)`],
    ])
  })

  it('fades in a row that was not shown before', () => {
    const { rerender } = render(<Rows keys={['a', 'b']} />)
    rerender(<Rows keys={['a', 'x', 'b']} />)
    expect(moves()).toEqual([
      ['x', 'fade'],
      ['b', `translateY(${-ROW}px)`],
    ])
  })

  it('moves nothing when the order is the same', () => {
    const { rerender } = render(<Rows keys={['a', 'b']} />)
    rerender(<Rows keys={['a', 'b']} />)
    expect(animate).not.toHaveBeenCalled()
  })

  it('moves nothing with reduced motion', () => {
    vi.stubGlobal('matchMedia', (query: string) => ({ matches: query.includes('reduce') }))
    const { rerender } = render(<Rows keys={['a', 'b']} />)
    rerender(<Rows keys={['b', 'a']} />)
    expect(animate).not.toHaveBeenCalled()
  })
})
