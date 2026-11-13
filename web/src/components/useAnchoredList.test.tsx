import { render } from '@testing-library/react'
import { useRef } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useAnchoredList } from './useAnchoredList'

function Probe({ rows, onStyle }: { rows: number; onStyle: (s: React.CSSProperties) => void }) {
  const anchor = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLUListElement>(null)
  const style = useAnchoredList(true, anchor, list, rows, () => {})
  onStyle(style)
  return (
    <>
      <button ref={anchor}>open</button>
      <ul ref={list} />
    </>
  )
}

// jsdom has no layout: the anchor's place and the window's height are stubbed.
function styleAt(anchorTop: number, windowHeight: number, rows = 20) {
  vi.stubGlobal('innerHeight', windowHeight)
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
    top: anchorTop,
    bottom: anchorTop + 32,
    left: 20,
    right: 220,
    width: 200,
    height: 32,
    x: 20,
    y: anchorTop,
    toJSON: () => ({}),
  })
  let last: React.CSSProperties = {}
  render(<Probe rows={rows} onStyle={(s) => (last = s)} />)
  return last
}

describe('useAnchoredList', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('opens below at its full height when there is room', () => {
    expect(styleAt(100, 800)).toMatchObject({ top: 136, bottom: undefined, maxHeight: 260 })
  })

  it('is no taller than the room above it when it opens above', () => {
    // #281: at its full 260px above a control 240px down a 500px window, its first rows were
    // above the window, where no scrolling reaches.
    const style = styleAt(240, 500)
    expect(style.top).toBeUndefined()
    expect(style.bottom).toBe(500 - 240 + 4)
    expect(style.maxHeight).toBe(240 - 4 - 8)
  })

  it('is no taller than the room below it when it stays below', () => {
    // A control near the top of a short window: more room below than above, but under 260px.
    const style = styleAt(40, 300)
    expect(style.top).toBe(76)
    expect(style.maxHeight).toBe(300 - 72 - 4 - 8)
  })
})
