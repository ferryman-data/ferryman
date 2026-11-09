import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { count, pathOf, TONE_CLASS, type Lineage, type LineageNode } from '../lib/dataFlow'
import ConnectorIcon from './ConnectorIcon'

type Path = { from: string; to: string; failing: boolean; d: string }

const rowsText = (n: number) => count(n, 'row', 'rows')

// What a connection's button says to assistive tech: everything its card shows, and what it does.
function connectionLabel(n: Extract<LineageNode, { kind: 'connection' }>): string {
  const verb = n.side === 'source' ? ['reads from', 'read from'] : ['writes to', 'write to']
  const used = `${count(n.pipelines, 'pipeline', 'pipelines')} ${verb[n.pipelines === 1 ? 0 : 1]} it`
  return `${n.name}: ${[used, ...(n.failing ? [`${n.failing} failing`] : []), rowsText(n.rows)].join(', ')}. Show its tables`
}

// The Data flow diagram (#212): cards in columns, what pipelines read on the left and what they
// write on the right, joined by lines drawn behind them. The cards are plain HTML, so a connection
// is a button, a pipeline's name a link, and names wrap rather than being cut; the lines are only
// drawn, from where the cards were laid out. Pointing at or focusing a card lights its path.
export default function LineageDiagram({
  lineage,
  heads,
  onOpenConnection,
}: {
  lineage: Lineage
  // Each column's heading, left to right.
  heads: string[]
  onOpenConnection: (id: string) => void
}) {
  const navigate = useNavigate()
  const box = useRef<HTMLDivElement>(null)
  const cards = useRef(new Map<string, HTMLElement>())
  const [paths, setPaths] = useState<Path[]>([])
  const [size, setSize] = useState({ width: 0, height: 0 })
  const [active, setActive] = useState<string | null>(null)
  // Walked once per card pointed at, not on every render while it is.
  const lit = useMemo(() => (active ? pathOf(lineage, active) : null), [lineage, active])

  const measure = useCallback(() => {
    const frame = box.current?.getBoundingClientRect()
    if (!frame) return
    setSize({ width: frame.width, height: frame.height })
    setPaths(
      lineage.links.flatMap((l) => {
        const a = cards.current.get(l.from)?.getBoundingClientRect()
        const b = cards.current.get(l.to)?.getBoundingClientRect()
        if (!a || !b) return []
        const [x1, y1] = [a.right - frame.left, a.top + a.height / 2 - frame.top]
        const [x2, y2] = [b.left - frame.left, b.top + b.height / 2 - frame.top]
        const bend = (x2 - x1) / 2
        return [{ ...l, d: `M${x1},${y1} C${x1 + bend},${y1} ${x2 - bend},${y2} ${x2},${y2}` }]
      }),
    )
  }, [lineage])

  // Drawn after layout, and again whenever the diagram or any card changes size (a window resized,
  // a font loaded, a name wrapping onto another line). A card in a shorter column can grow while
  // the diagram, as tall as its tallest column, stays the same size, and still move its lines.
  useLayoutEffect(() => {
    const frame = requestAnimationFrame(measure)
    if (typeof ResizeObserver === 'undefined' || !box.current) return () => cancelAnimationFrame(frame)
    const observer = new ResizeObserver(() => measure())
    observer.observe(box.current)
    for (const card of cards.current.values()) observer.observe(card)
    return () => {
      cancelAnimationFrame(frame)
      observer.disconnect()
    }
  }, [measure])

  const place = (key: string) => (el: HTMLElement | null) => {
    if (el) cards.current.set(key, el)
    else cards.current.delete(key)
  }

  const card = (n: LineageNode) => {
    const on = lit?.has(n.key) ? ' on' : ''
    if (n.kind === 'connection')
      return (
        <button
          type="button"
          className={`lineage-card action${n.failing ? ' fail' : ''}${on}`}
          aria-label={connectionLabel(n)}
          onClick={() => onOpenConnection(n.connectionId)}
        >
          <span className="lineage-name">
            <ConnectorIcon connector={n.connector} />
            <span>{n.name}</span>
          </span>
          <span className="lineage-meta">
            {count(n.pipelines, 'pipeline', 'pipelines')}
            {n.failing > 0 && <span className="pill fail">{n.failing} failing</span>}
          </span>
          <span className="lineage-figure">{rowsText(n.rows)}</span>
        </button>
      )
    if (n.kind === 'pipeline')
      return (
        <div
          className={`lineage-card clickable${n.standing.tone === 'fail' ? ' fail' : ''}${on}`}
          onClick={(e) => {
            if (!(e.target as HTMLElement).closest('a')) navigate(`/pipelines/${n.pipelineId}`)
          }}
        >
          <Link to={`/pipelines/${n.pipelineId}`} className="link lineage-name">
            {n.name}
          </Link>
          <span className="lineage-meta">
            <span className={TONE_CLASS[n.standing.tone]}>{n.standing.text}</span>
          </span>
          <span className="lineage-figure">
            {rowsText(n.rows)} in {count(n.runs, 'run', 'runs')}
          </span>
        </div>
      )
    return (
      <div className={`lineage-card${on}`}>
        <span className="lineage-name mono">
          <ConnectorIcon connector={n.connector} />
          <span>{n.name}</span>
        </span>
        <span className="lineage-meta">{n.connection}</span>
      </div>
    )
  }

  return (
    <div className={`lineage cols-${lineage.columns.length}`} ref={box}>
      <svg className="lineage-lines" width={size.width} height={size.height} aria-hidden="true">
        {paths.map((p) => (
          <path
            key={`${p.from}>${p.to}`}
            d={p.d}
            className={`lineage-link${p.failing ? ' fail' : ''}${lit?.has(p.from) && lit.has(p.to) ? ' on' : ''}`}
          />
        ))}
      </svg>
      {lineage.columns.map((column, i) => (
        <div className="lineage-col" key={heads[i]}>
          <h3 className="lineage-head" id={`lineage-head-${i}`}>
            {heads[i]}
          </h3>
          <ul aria-labelledby={`lineage-head-${i}`}>
            {column.map((n) => (
              <li
                key={n.key}
                ref={place(n.key)}
                onMouseEnter={() => setActive(n.key)}
                onMouseLeave={() => setActive(null)}
                onFocus={() => setActive(n.key)}
                onBlur={() => setActive(null)}
              >
                {card(n)}
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  )
}
