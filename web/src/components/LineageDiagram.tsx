import { useCallback, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useCan } from '../auth/permissions'
import { count, pathOf, TONE_CLASS, type Lineage, type LineageNode } from '../lib/dataFlow'
import ConnectorIcon from './ConnectorIcon'
import { PipelineIcon } from './ActionIcons'

type Path = { from: string; to: string; failing: boolean; d: string }

const rowsText = (n: number) => count(n, 'row', 'rows')

// A card's figure: the number alone in the mono face, its unit in the interface's.
function Counted({ n, one, many }: { n: number; one: string; many: string }) {
  return (
    <>
      <span className="mono">{n.toLocaleString('en-US')}</span> {n === 1 ? one : many}
    </>
  )
}

// The kinds of line, each with its own arrowhead and start dot, colored as the line is.
const LINE_KINDS = ['', 'fail', 'on', 'fail-on'] as const
const lineKind = (failing: boolean, on: boolean) =>
  failing && on ? 'fail-on' : failing ? 'fail' : on ? 'on' : ''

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
  const can = useCan()
  // The markers' ids, unique to this diagram, in characters a url(#…) reference takes as they are.
  const markers = `lineage${useId().replace(/[^a-zA-Z0-9]/g, '')}`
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
            <span className="lineage-icon">
              <ConnectorIcon connector={n.connector} />
            </span>
            <span>{n.name}</span>
          </span>
          <span className="lineage-sub">
            <span className="lineage-meta">
              {count(n.pipelines, 'pipeline', 'pipelines')}
              {n.failing > 0 && <span className="pill fail">{n.failing} failing</span>}
            </span>
            <span className="lineage-figure">
              <Counted n={n.rows} one="row" many="rows" />
            </span>
          </span>
        </button>
      )
    if (n.kind === 'pipeline')
      return (
        <div
          className={`lineage-card clickable${n.standing.tone === 'fail' ? ' fail' : ''}${n.held ? ' held' : ''}${on}`}
          onClick={(e) => {
            if (!(e.target as HTMLElement).closest('a')) navigate(`/pipelines/${n.pipelineId}`)
          }}
        >
          <span className="lineage-name">
            <span className="lineage-icon">
              <PipelineIcon />
            </span>
            <Link to={`/pipelines/${n.pipelineId}`} className="link">
              {n.name}
            </Link>
          </span>
          <span className="lineage-sub">
            <span className="lineage-meta">
              <span className={TONE_CLASS[n.standing.tone]}>{n.standing.text}</span>
              {n.job &&
                (can('jobs:view') ? (
                  <span>
                    in job{' '}
                    <Link to={`/jobs/${n.job.id}`} className="link">
                      {n.job.name}
                    </Link>
                  </span>
                ) : (
                  <span>in job {n.job.name}</span>
                ))}
            </span>
            <span className="lineage-figure">
              <Counted n={n.rows} one="row" many="rows" /> in <Counted n={n.runs} one="run" many="runs" />
            </span>
          </span>
        </div>
      )
    return (
      <div className={`lineage-card${on}`}>
        <span className="lineage-name">
          <span className="lineage-icon">
            <ConnectorIcon connector={n.connector} />
          </span>
          <span className="mono">{n.name}</span>
        </span>
        <span className="lineage-sub">
          <span className="lineage-meta">{n.connection}</span>
        </span>
      </div>
    )
  }

  return (
    <div className={`lineage cols-${lineage.columns.length}`} ref={box}>
      <svg className="lineage-lines" width={size.width} height={size.height} aria-hidden="true">
        <defs>
          {LINE_KINDS.map((kind) => (
            <g key={kind || 'plain'}>
              <marker
                id={`${markers}-end${kind}`}
                className={`lineage-marker ${kind}`}
                viewBox="0 0 8 8"
                refX="8"
                refY="4"
                markerWidth="8"
                markerHeight="8"
                markerUnits="userSpaceOnUse"
                orient="auto"
              >
                <path d="M0,0.5 L8,4 L0,7.5 Z" />
              </marker>
              <marker
                id={`${markers}-start${kind}`}
                className={`lineage-marker ${kind}`}
                viewBox="0 0 6 6"
                refX="3"
                refY="3"
                markerWidth="6"
                markerHeight="6"
                markerUnits="userSpaceOnUse"
              >
                <circle cx="3" cy="3" r="3" />
              </marker>
            </g>
          ))}
        </defs>
        {paths.map((p) => {
          const kind = lineKind(p.failing, !!(lit?.has(p.from) && lit.has(p.to)))
          return (
            <path
              key={`${p.from}>${p.to}`}
              d={p.d}
              className={`lineage-link ${kind}`}
              markerStart={`url(#${markers}-start${kind})`}
              markerEnd={`url(#${markers}-end${kind})`}
            />
          )
        })}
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
