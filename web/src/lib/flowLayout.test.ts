import { describe, expect, it } from 'vitest'
import { CARD_MAX, CARD_MIN, fit, GAP_MAX, GAP_MIN, layoutFlow, reach } from './flowLayout'

const size = { card: 240, gap: 100, height: 64 }

describe('fit', () => {
  it('gives cards the room there is, between its narrowest and widest', () => {
    expect(fit(2000, 3)).toEqual({ card: CARD_MAX, gap: GAP_MAX })
    expect(fit(300, 3)).toEqual({ card: CARD_MIN, gap: GAP_MIN })
    const { card, gap } = fit(1000, 3)
    expect(3 * card + 2 * gap).toBeLessThanOrEqual(1000)
    expect(card).toBeGreaterThan(CARD_MIN)
  })

  it('has no gap to divide by with one column', () => {
    expect(fit(1000, 1).card).toBe(CARD_MAX)
    // One column leaves no gap: a card as wide as the room fits it.
    expect(fit(CARD_MAX, 1).card).toBe(CARD_MAX)
    expect(fit(260, 1).card).toBe(260)
  })
})

describe('layoutFlow', () => {
  it('puts each column at one left edge, in the order given, a gap apart', () => {
    const layout = layoutFlow(
      [['a'], ['b'], ['c']],
      [
        { from: 'a', to: 'b' },
        { from: 'b', to: 'c' },
      ],
      size,
    )
    expect(layout.columns).toEqual([0, 340, 680])
    expect(layout.width).toBe(920)
    expect(layout.height).toBe(64)
    // Level cards are joined by a straight line, from one's right edge to the next's left.
    expect(layout.paths[0].d).toBe('M240,32 C290,32 290,32 340,32')
  })

  it('keeps cards of a column from touching', () => {
    const layout = layoutFlow(
      [['a', 'b', 'c'], ['d']],
      ['a', 'b', 'c'].map((from) => ({ from, to: 'd' })),
      size,
    )
    const ys = ['a', 'b', 'c'].map((k) => layout.boxes.get(k)!.y).sort((x, y) => x - y)
    expect(ys[1] - ys[0]).toBeGreaterThanOrEqual(64)
    expect(ys[2] - ys[1]).toBeGreaterThanOrEqual(64)
  })

  it('orders a column to cross fewer lines, unless told to keep the order given', () => {
    const columns = [
      ['a', 'b'],
      ['x', 'y'],
    ]
    const crossed = [
      { from: 'a', to: 'y' },
      { from: 'b', to: 'x' },
    ]
    const free = layoutFlow(columns, crossed, size)
    const above = (layout: typeof free, one: string, other: string) =>
      layout.boxes.get(one)!.y < layout.boxes.get(other)!.y
    expect(above(free, 'a', 'b')).toBe(above(free, 'y', 'x'))
    const kept = layoutFlow(columns, crossed, size, true)
    expect(kept.order).toEqual(columns)
  })

  it('leaves out a line to a card that is not there, and carries a line’s tone', () => {
    const layout = layoutFlow(
      [['a'], ['b']],
      [
        { from: 'a', to: 'b', tone: 'fail' },
        { from: 'a', to: 'gone' },
      ],
      size,
    )
    expect(layout.paths).toHaveLength(1)
    expect(layout.paths[0].tone).toBe('fail')
  })
})

describe('reach', () => {
  const lines = [
    { from: 't1', to: 'a' },
    { from: 't1', to: 'b' },
    { from: 'a', to: 'out-a' },
    { from: 'b', to: 'out-b' },
  ]

  it('follows a card upstream and down, never across to its siblings', () => {
    expect([...reach(lines, 'a', true)].sort()).toEqual(['a', 'out-a', 't1'])
    expect(reach(lines, 't1', true).size).toBe(5)
  })

  it('stops at the cards beside it when not told to go far', () => {
    expect([...reach(lines, 't1', false)].sort()).toEqual(['a', 'b', 't1'])
    expect([...reach(lines, 'out-a', false)].sort()).toEqual(['a', 'out-a'])
  })
})
