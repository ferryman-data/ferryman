import { act, render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import TableScroll from './TableScroll'

// jsdom lays nothing out: the frame's widths are given, and the observer is run by hand.
let resized: () => void = () => {}
const widths = (el: Element, scroll: number, client: number) => {
  Object.defineProperty(el, 'scrollWidth', { configurable: true, value: scroll })
  Object.defineProperty(el, 'clientWidth', { configurable: true, value: client })
}

afterEach(() => vi.unstubAllGlobals())

describe('TableScroll', () => {
  it('is the table frame, and says nothing of panning where it cannot measure', () => {
    const { container } = render(
      <TableScroll>
        <table />
      </TableScroll>,
    )
    expect(container.firstElementChild).toHaveClass('table-scroll')
    expect(container.firstElementChild).not.toHaveClass('pans')
  })

  it('says it pans only while its table is wider than it', () => {
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(run: () => void) {
          resized = run
        }
        observe() {}
        disconnect() {}
      },
    )
    const { container } = render(
      <TableScroll>
        <table />
      </TableScroll>,
    )
    const frame = container.firstElementChild as HTMLElement
    expect(frame).not.toHaveClass('pans')
    widths(frame, 1192, 962)
    act(() => resized())
    expect(frame).toHaveClass('pans')
    widths(frame, 962, 962)
    act(() => resized())
    expect(frame).not.toHaveClass('pans')
  })
})
