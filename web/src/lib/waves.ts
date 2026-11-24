// The water behind the sign-in page and the app's pages (components/Waves): five lines of sea, back
// to front, each a sum of Gerstner (trochoidal) waves, so crests are sharp and troughs broad, as
// water's are, and no two crests alike. Drawn once from fixed seeds: the same sea on every load.
// Why it is drawn this way: docs/decisions/design-system.md, "Water that reads as water".

// The drawing's own units; the SVG stretches them to the window (preserveAspectRatio="none").
export const WAVES_WIDTH = 1440
export const WAVES_HEIGHT = 320

// Seeded, so the sea never changes between loads (mulberry32).
function random(seed: number) {
  let s = seed >>> 0
  return () => {
    s = (s + 0x6d2b79f5) >>> 0
    let t = s
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

interface Line {
  y: number // the line's mean height
  amp: number // its main wave's height
  wl: number // its main wave's length
  seed: number
}

// One line across the width: a main wave and three shorter ones on it, under a slow swell that
// makes sets of bigger and smaller waves.
function profile({ y, amp, wl, seed }: Line, steep = 0.8, parts = 4): [number, number][] {
  const r = random(seed)
  const waves = Array.from({ length: parts }, (_, i) => {
    const length = wl * (i === 0 ? 1 : 0.35 + r() * 0.5)
    return {
      k: (2 * Math.PI) / length,
      a: amp * (i === 0 ? 1 : 0.18 + r() * 0.22),
      phase: r() * 2 * Math.PI,
      q: steep * (i === 0 ? 0.75 : 0.12),
    }
  })
  const swell = { k: (2 * Math.PI) / (wl * (2.6 + r() * 1.5)), phase: r() * 2 * Math.PI }
  // Gerstner: each point moves sideways as well as up, gathering at the crests.
  const n = Math.ceil(WAVES_WIDTH / 3) + 40
  const pts: [number, number][] = []
  for (let j = -20; j < n; j++) {
    const x0 = (j * WAVES_WIDTH) / (n - 40)
    const e = 0.7 + 0.3 * Math.sin(swell.k * x0 + swell.phase)
    let x = x0
    let h = 0
    for (const w of waves) {
      const th = w.k * x0 + w.phase
      x -= (w.q / w.k) * e * Math.sin(th)
      h += w.a * e * Math.cos(th)
    }
    pts.push([x, y - h])
  }
  // A steep sum can fold back on itself: keep x in order.
  for (let i = 1; i < pts.length; i++) if (pts[i][0] < pts[i - 1][0]) pts[i][0] = pts[i - 1][0]
  // Every 4 units across the width.
  const out: [number, number][] = []
  let i = 0
  for (let x = 0; x <= WAVES_WIDTH; x += 4) {
    while (i < pts.length - 2 && pts[i + 1][0] < x) i++
    const [x1, y1] = pts[i]
    const [x2, y2] = pts[i + 1]
    const t = x2 === x1 ? 0 : (x - x1) / (x2 - x1)
    out.push([x, y1 + (y2 - y1) * Math.max(0, Math.min(1, t))])
  }
  return out
}

// Further lines are lower, shorter and packed closer together, as a sea seen from its shore is.
const COUNT = 5
const LINES: Line[] = Array.from({ length: COUNT }, (_, i) => {
  const t = i / (COUNT - 1)
  return {
    y: 95 + 160 * Math.pow(t, 1.6),
    amp: 3 + 11 * t,
    wl: 70 + 260 * t,
    seed: 500 + i * 13,
  }
})

const round = (n: number) => Math.round(n * 10) / 10

// Each line's top edge, back to front, as SVG path data; a layer's fill is its edge closed along
// the foot of the drawing (wavesFill).
export const WAVE_EDGES: readonly string[] = LINES.map(
  (line) =>
    'M' +
    profile(line)
      .map(([x, y]) => `${round(x)},${round(y)}`)
      .join('L'),
)

export function wavesFill(edge: string) {
  return `${edge}L${WAVES_WIDTH},${WAVES_HEIGHT}L0,${WAVES_HEIGHT}Z`
}
