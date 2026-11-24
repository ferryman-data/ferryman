import { describe, expect, it } from 'vitest'
import { WAVE_EDGES, WAVES_HEIGHT, WAVES_WIDTH, wavesFill } from './waves'

const points = (edge: string) =>
  edge
    .slice(1)
    .split('L')
    .map((p) => p.split(',').map(Number))

describe('WAVE_EDGES', () => {
  it('draws five lines, each across the whole width, left to right, inside the drawing', () => {
    expect(WAVE_EDGES).toHaveLength(5)
    for (const edge of WAVE_EDGES) {
      const pts = points(edge)
      expect(pts[0][0]).toBe(0)
      expect(pts.at(-1)![0]).toBe(WAVES_WIDTH)
      for (let i = 1; i < pts.length; i++) expect(pts[i][0]).toBeGreaterThan(pts[i - 1][0])
      for (const [, y] of pts) {
        expect(y).toBeGreaterThan(0)
        expect(y).toBeLessThan(WAVES_HEIGHT)
      }
    }
  })

  it('puts each line, on average, below the one behind it', () => {
    const mean = (edge: string) => {
      const ys = points(edge).map(([, y]) => y)
      return ys.reduce((a, b) => a + b, 0) / ys.length
    }
    const means = WAVE_EDGES.map(mean)
    for (let i = 1; i < means.length; i++) expect(means[i]).toBeGreaterThan(means[i - 1])
  })
})

describe('wavesFill', () => {
  it('closes an edge along the foot of the drawing', () => {
    expect(wavesFill('M0,10L1440,12')).toBe(`M0,10L1440,12L${WAVES_WIDTH},${WAVES_HEIGHT}L0,${WAVES_HEIGHT}Z`)
  })
})
