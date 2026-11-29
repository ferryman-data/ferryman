import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react'
import { fit, layoutFlow, type FlowLine } from '../lib/flowLayout'

// The canvas's padding each side, and the room a column's heading takes over its cards.
const PAD = 24
const HEAD = 28
// The room assumed until the canvas is measured, and where it can't be (a test's DOM).
const ROOM = 1100

const LINE_KINDS = ['', 'fail', 'active', 'pending', 'on', 'fail-on'] as const

// Every card joined to this one: all the way up and down its lines, or only its neighbors.
function reach(lines: FlowLine[], key: string, far: boolean): Set<string> {
  const seen = new Set([key])
  for (const [here, there] of [
    ['from', 'to'],
    ['to', 'from'],
  ] as const) {
    const queue = [key]
    for (let i = 0; i < queue.length; i++)
      for (const l of lines)
        if (l[here] === queue[i] && !seen.has(l[there])) {
          seen.add(l[there])
          if (far) queue.push(l[there])
        }
    if (!far) queue.length = 1
  }
  return seen
}

// A diagram of cards in columns joined by lines, left to right: Data flow's and a job's. The
// cards are HTML, each column a list under its heading, so a card can hold a link or be a button
// and is read in order; where each sits and how the lines run is worked out (lib/flowLayout), never
// measured from the page. Pointing at or focusing a card lights what it is joined to and quiets
// the rest.
export default function FlowDiagram<T extends { key: string }>({
  label,
  columns,
  heads,
  lines,
  cardHeight,
  follow = 'path',
  keepOrder = false,
  children,
}: {
  label?: string
  columns: T[][]
  // Each column's heading, left to right.
  heads: string[]
  lines: FlowLine[]
  cardHeight: number
  // What lights with a card: everything up and down its lines, or only the cards next to it.
  follow?: 'path' | 'beside'
  // Whether each column stays in the order given, or takes the one that crosses the fewest lines.
  keepOrder?: boolean
  children: (card: T, lit: boolean) => ReactNode
}) {
  const markers = `flow${useId().replace(/[^a-zA-Z0-9]/g, '')}`
  const box = useRef<HTMLDivElement>(null)
  const [room, setRoom] = useState(ROOM)
  const [active, setActive] = useState<string | null>(null)

  useEffect(() => {
    const el = box.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => {
      if (el.clientWidth > 0) setRoom(el.clientWidth - 2 * PAD)
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  const size = fit(room, columns.length)
  const layout = useMemo(
    () =>
      layoutFlow(
        columns.map((column) => column.map((n) => n.key)),
        lines,
        { ...size, height: cardHeight },
        keepOrder,
      ),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- size is two numbers, compared as such
    [columns, lines, size.card, size.gap, cardHeight, keepOrder],
  )
  const lit = useMemo(
    () => (active ? reach(lines, active, follow === 'path') : null),
    [lines, active, follow],
  )

  return (
    <div className="flow" ref={box} role="group" aria-label={label}>
      <div
        className={`flow-canvas${lit ? ' following' : ''}`}
        style={{ width: layout.width, height: layout.height + HEAD }}
      >
        {columns.map((column, i) => (
          <div key={heads[i]}>
            <h3 className="flow-head" id={`${markers}-head-${i}`} style={{ left: layout.columns[i] }}>
              {heads[i]}
            </h3>
            <ul aria-labelledby={`${markers}-head-${i}`}>
              {layout.order[i].map((key) => {
                const n = column.find((c) => c.key === key)!
                const at = layout.boxes.get(n.key)
                const on = lit?.has(n.key) ?? false
                return (
                  <li
                    key={n.key}
                    className={`flow-node${on ? ' on' : ''}`}
                    style={at && { left: at.x, top: at.y + HEAD, width: at.width, height: at.height }}
                    onMouseEnter={() => setActive(n.key)}
                    onMouseLeave={() => setActive(null)}
                    onFocus={() => setActive(n.key)}
                    onBlur={() => setActive(null)}
                  >
                    {children(n, on)}
                  </li>
                )
              })}
            </ul>
          </div>
        ))}
        <svg className="flow-lines" width={layout.width} height={layout.height + HEAD} aria-hidden="true">
          <defs>
            {LINE_KINDS.map((kind) => (
              <marker
                key={kind || 'plain'}
                id={`${markers}-end${kind}`}
                className={`flow-marker ${kind}`}
                viewBox="0 0 8 8"
                refX="7.5"
                refY="4"
                markerWidth="8"
                markerHeight="8"
                markerUnits="userSpaceOnUse"
                orient="auto"
              >
                <path d="M1,1 L7,4 L1,7" />
              </marker>
            ))}
          </defs>
          <g transform={`translate(0 ${HEAD})`}>
            {layout.paths.map((p) => {
              const on = !!(
                lit?.has(p.from) &&
                lit.has(p.to) &&
                (p.from === active || p.to === active || follow === 'path')
              )
              const kind = on ? (p.tone === 'fail' ? 'fail-on' : 'on') : (p.tone ?? '')
              return (
                <path
                  key={`${p.from}>${p.to}`}
                  d={p.d}
                  className={`flow-line ${kind}${lit && !on ? ' quiet' : ''}`}
                  markerEnd={`url(#${markers}-end${kind})`}
                />
              )
            })}
            {/* Where lines leave a card: a dot on its edge, once however many leave it. */}
            {[...new Set(layout.paths.map((p) => p.from))].map((key) => {
              const b = layout.boxes.get(key)!
              return (
                <circle key={key} className="flow-port" cx={b.x + b.width} cy={b.y + b.height / 2} r="3.5" />
              )
            })}
          </g>
        </svg>
      </div>
    </div>
  )
}
