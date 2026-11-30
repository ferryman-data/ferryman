import dagre from '@dagrejs/dagre'

export interface FlowLine {
  from: string
  to: string
  // How the line is drawn: a failing pipeline's, one data is moving along now, or one not reached.
  tone?: 'fail' | 'active' | 'pending'
}

export interface Box {
  x: number
  y: number
  width: number
  height: number
}

export interface FlowLayout {
  width: number
  height: number
  boxes: Map<string, Box>
  // Each column's cards top to bottom, as placed.
  order: string[][]
  // Each column's left edge, by where its cards were placed.
  columns: number[]
  paths: (FlowLine & { d: string })[]
}

// The narrowest and widest a card is drawn, and the least room the lines between two columns get.
export const CARD_MIN = 216
export const CARD_MAX = 320
export const GAP_MIN = 88
export const GAP_MAX = 200
const ROW_GAP = 16

// A card as wide as the room allows, and the columns spread over what is left: the diagram fills
// its canvas up to a point, and scrolls sideways only when the narrowest cards don't fit.
export function fit(room: number, columns: number): { card: number; gap: number } {
  // One column has no gap to leave room for: its card takes the whole room.
  const gaps = columns - 1
  const card = Math.min(CARD_MAX, Math.max(CARD_MIN, Math.floor((room - gaps * GAP_MIN) / columns)))
  const gap = Math.min(GAP_MAX, Math.max(GAP_MIN, Math.floor((room - columns * card) / Math.max(gaps, 1))))
  return { card, gap }
}

// Where every card sits and how every line runs, left to right: the columns are the caller's, the
// order within each and the height each card sits at are dagre's, which keeps a card level with
// what it joins and its lines from crossing where it can.
export function layoutFlow(
  columns: string[][],
  lines: FlowLine[],
  size: { card: number; gap: number; height: number },
  // Each column top to bottom as given (a job's steps, whose order is the job's), rather than in
  // the order that crosses the fewest lines.
  keepOrder = false,
): FlowLayout {
  const g = new dagre.graphlib.Graph()
  g.setGraph({ rankdir: 'LR', nodesep: ROW_GAP, ranksep: size.gap, marginx: 0, marginy: 0 })
  g.setDefaultEdgeLabel(() => ({}))
  for (const column of columns)
    for (const key of column) g.setNode(key, { width: size.card, height: size.height })
  for (const l of lines) if (g.hasNode(l.from) && g.hasNode(l.to)) g.setEdge(l.from, l.to)
  dagre.layout(
    g,
    keepOrder
      ? {
          constraints: columns.flatMap((column) =>
            column.slice(1).map((key, i) => ({ left: column[i], right: key })),
          ),
        }
      : undefined,
  )

  const boxes = new Map<string, Box>()
  let width = 0
  let height = 0
  for (const key of g.nodes()) {
    const n = g.node(key)
    const box = { x: n.x - n.width / 2, y: n.y - n.height / 2, width: n.width, height: n.height }
    boxes.set(key, box)
    width = Math.max(width, box.x + box.width)
    height = Math.max(height, box.y + box.height)
  }
  const paths = lines.flatMap((l) => {
    const a = boxes.get(l.from)
    const b = boxes.get(l.to)
    if (!a || !b) return []
    const [x1, y1, x2, y2] = [a.x + a.width, a.y + a.height / 2, b.x, b.y + b.height / 2]
    const bend = (x2 - x1) / 2
    return [{ ...l, d: `M${x1},${y1} C${x1 + bend},${y1} ${x2 - bend},${y2} ${x2},${y2}` }]
  })
  return {
    width,
    height,
    boxes,
    order: columns.map((column) =>
      [...column].sort((a, b) => (boxes.get(a)?.y ?? 0) - (boxes.get(b)?.y ?? 0)),
    ),
    columns: columns.map((column) => Math.min(...column.map((key) => boxes.get(key)?.x ?? 0))),
    paths,
  }
}

// Every card joined to this one: all the way up and down its lines, or only its neighbors. Each
// card's neighbors either way are found in one pass over the lines, so the walk visits each card
// and line once.
export function reach(lines: FlowLine[], key: string, far: boolean): Set<string> {
  const next = new Map<string, string[]>()
  const previous = new Map<string, string[]>()
  const add = (map: Map<string, string[]>, card: string, neighbor: string) => {
    const list = map.get(card)
    if (list) list.push(neighbor)
    else map.set(card, [neighbor])
  }
  for (const l of lines) {
    add(next, l.from, l.to)
    add(previous, l.to, l.from)
  }
  const seen = new Set([key])
  for (const neighbors of [next, previous]) {
    const queue = [key]
    for (let i = 0; i < queue.length; i++)
      for (const card of neighbors.get(queue[i]) ?? [])
        if (!seen.has(card)) {
          seen.add(card)
          if (far) queue.push(card)
        }
  }
  return seen
}
