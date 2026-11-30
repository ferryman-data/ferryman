import { useMemo } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useCan } from '../auth/permissions'
import { count, TONE_CLASS, type Lineage, type LineageNode } from '../lib/dataFlow'
import type { FlowLine } from '../lib/flowLayout'
import ConnectorIcon from './ConnectorIcon'
import FlowDiagram from './FlowDiagram'
import { PipelineIcon } from './ActionIcons'
import { FullText } from './Tooltip'

const CARD_HEIGHT = 64

const rowsText = (n: number) => count(n, 'row', 'rows')

// A card's figure: the number alone in the mono face, its unit in the interface's.
function Counted({ n, one, many }: { n: number; one: string; many: string }) {
  return (
    <>
      <span className="mono">{n.toLocaleString('en-US')}</span> {n === 1 ? one : many}
    </>
  )
}

// What a connection's button says to assistive tech: everything its card shows, and what it does.
function connectionLabel(n: Extract<LineageNode, { kind: 'connection' }>): string {
  const verb = n.side === 'source' ? ['reads from', 'read from'] : ['writes to', 'write to']
  const used = `${count(n.pipelines, 'pipeline', 'pipelines')} ${verb[n.pipelines === 1 ? 0 : 1]} it`
  return `${n.name}: ${[used, ...(n.failing ? [`${n.failing} failing`] : []), rowsText(n.rows)].join(', ')}. Show its tables`
}

// The Data flow diagram (#212): what pipelines read on the left and what they write on the right,
// on the shared diagram (FlowDiagram). A connection is a button, a pipeline's name a link, a
// table only shown. Pointing at or focusing a card lights its path.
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
  const lines = useMemo<FlowLine[]>(
    () =>
      lineage.links.map((l) => ({
        from: l.from,
        to: l.to,
        tone: l.failing ? 'fail' : l.moving ? 'active' : undefined,
      })),
    [lineage],
  )

  const card = (n: LineageNode) => {
    if (n.kind === 'connection')
      return (
        // The whole button shows what its card cuts, a name or a figure, on hover and on the
        // keyboard's focus alike.
        <FullText text={`${n.name}: ${count(n.pipelines, 'pipeline', 'pipelines')}, ${rowsText(n.rows)}`}>
          <button
            type="button"
            className={`flow-card action${n.failing ? ' fail' : ''}`}
            aria-label={connectionLabel(n)}
            onClick={() => onOpenConnection(n.connectionId)}
          >
            <span className="flow-top">
              <span className="flow-icon">
                <ConnectorIcon connector={n.connector} />
              </span>
              <span className="flow-name">{n.name}</span>
              {n.failing > 0 && <span className="pill fail">{n.failing} failing</span>}
            </span>
            <span className="flow-sub">
              <span className="flow-meta">{count(n.pipelines, 'pipeline', 'pipelines')}</span>
              <span className="flow-figure">
                <Counted n={n.rows} one="row" many="rows" />
              </span>
            </span>
          </button>
        </FullText>
      )
    if (n.kind === 'pipeline') {
      const job = n.job ? `in job ${n.job.name}` : ''
      return (
        <div
          className={`flow-card action${n.standing.tone === 'fail' ? ' fail' : ''}${n.standing.text === 'Running' ? ' running' : ''}${n.held ? ' held' : ''}`}
          onClick={(e) => {
            if (!(e.target as HTMLElement).closest('a')) navigate(`/pipelines/${n.pipelineId}`)
          }}
        >
          <span className="flow-top">
            <span className="flow-icon">
              <PipelineIcon />
            </span>
            <FullText text={n.name}>
              <Link to={`/pipelines/${n.pipelineId}`} className="link flow-name">
                {n.name}
              </Link>
            </FullText>
            <span className={TONE_CLASS[n.standing.tone]}>{n.standing.text}</span>
          </span>
          <span className="flow-sub">
            {n.job && (
              <FullText text={job}>
                <span className="flow-meta">
                  in job{' '}
                  {can('jobs:view') ? (
                    <Link to={`/jobs/${n.job.id}`} className="link">
                      {n.job.name}
                    </Link>
                  ) : (
                    n.job.name
                  )}
                </span>
              </FullText>
            )}
            <FullText text={`${rowsText(n.rows)} in ${count(n.runs, 'run', 'runs')}`}>
              <span className="flow-figure">
                <Counted n={n.rows} one="row" many="rows" /> in <Counted n={n.runs} one="run" many="runs" />
              </span>
            </FullText>
          </span>
        </div>
      )
    }
    return (
      <div className="flow-card">
        <span className="flow-top">
          <span className="flow-icon">
            <ConnectorIcon connector={n.connector} />
          </span>
          <FullText text={n.name}>
            <span className="flow-name mono">{n.name}</span>
          </FullText>
        </span>
        <span className="flow-sub">
          <FullText text={n.connection}>
            <span className="flow-meta">{n.connection}</span>
          </FullText>
        </span>
      </div>
    )
  }

  return (
    <FlowDiagram columns={lineage.columns} heads={heads} lines={lines} cardHeight={CARD_HEIGHT}>
      {card}
    </FlowDiagram>
  )
}
