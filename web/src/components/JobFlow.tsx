import { useMemo } from 'react'
import { Link } from 'react-router-dom'
import type { JobRunStep, JobStep } from '../api/client'
import type { FlowLine } from '../lib/flowLayout'
import { groupsOf, stepName, stepStatusClass, stepStatusLabel } from '../lib/jobs'
import { formatBetween, isActive, pipelineStatusClass, statusLabel } from '../lib/runs'
import { placeText } from '../lib/target'
import { PipelineIcon, SqlIcon } from './ActionIcons'
import FlowDiagram from './FlowDiagram'
import { FullText } from './Tooltip'

type FlowStep = JobStep & Partial<Pick<JobRunStep, 'status' | 'attempts' | 'waiting_on'>>
type Card = { key: string; step: FlowStep }

const CARD_HEIGHT = 64
const FAILED = new Set(['FAILED', 'CONFIG_ERROR'])
const AHEAD = new Set(['PENDING', 'NOT_RUN', 'SKIPPED'])
// Under way: past the queue, where a step waits for a worker or for a retry's delay, and not held.
const moving = (step: FlowStep) =>
  step.status !== undefined && step.status !== 'QUEUED' && isActive(step.status) && !step.waiting_on

// A job's steps as they run, on the shared diagram (FlowDiagram): a column per group, left to
// right, the steps of a group one under another, every step joined to each of the next group's.
// Given a run's steps it shows how each went, the lines into a step still ahead dashed and into
// one running now moving; given a job's, a pipeline that is not active.
export default function JobFlow({ steps, label }: { steps: FlowStep[]; label: string }) {
  const { columns, heads, lines } = useMemo(() => {
    const groups = groupsOf(steps)
    const columns: Card[][] = groups.map(([first, end]) =>
      steps.slice(first, end).map((step, i) => ({ key: `step${first + i}`, step })),
    )
    const heads = groups.map(([first, end]) =>
      end - first === 1
        ? `Step ${first + 1}`
        : `Steps ${first + 1} ${end - first === 2 ? 'and' : 'to'} ${end}, together`,
    )
    const lines: FlowLine[] = columns.slice(1).flatMap((column, g) =>
      columns[g].flatMap((from) =>
        column.map((to) => ({
          from: from.key,
          to: to.key,
          tone:
            to.step.status === undefined
              ? undefined
              : AHEAD.has(to.step.status)
                ? ('pending' as const)
                : moving(to.step)
                  ? ('active' as const)
                  : undefined,
        })),
      ),
    )
    return { columns, heads, lines }
  }, [steps])
  return (
    <FlowDiagram
      label={label}
      columns={columns}
      heads={heads}
      lines={lines}
      cardHeight={CARD_HEIGHT}
      follow="beside"
      keepOrder
    >
      {({ step }) => <FlowCard step={step} />}
    </FlowDiagram>
  )
}

function FlowCard({ step }: { step: FlowStep }) {
  const last = step.attempts?.at(-1)
  // A capped pipeline is read in parts, each a run of its own: the card says what the whole step
  // read and how long it took, from its first run's start. Each part's own figures are the Steps
  // list's.
  const parts = (step.kind === 'PIPELINE' ? (step.attempts ?? []) : []).filter(
    (a) => a.started_at && a.rows_read != null && (a.status === 'SUCCEEDED' || a === last),
  )
  const read = parts.length > 0 ? parts.reduce((n, a) => n + (a.rows_read ?? 0), 0) : null
  const began =
    (step.kind === 'PIPELINE' && step.attempts?.find((a) => a.started_at)?.started_at) || last?.started_at
  const off =
    step.status === undefined &&
    step.kind === 'PIPELINE' &&
    step.pipeline_status &&
    step.pipeline_status !== 'ACTIVE'
  const held = off || Boolean(step.waiting_on)
  const failed = step.status !== undefined && FAILED.has(step.status)
  const running = moving(step)
  const ahead = step.status !== undefined && AHEAD.has(step.status)
  const name = stepName(step)
  const meta =
    step.kind === 'SQL'
      ? `SQL on ${step.connection_name ?? 'a deleted connection'}`
      : step.writes_to
        ? `writes ${placeText(step.writes_to.namespace, step.writes_to.table, step.writes_to.separator)}`
        : 'Pipeline'
  const rowsText = (n: number) => `${n.toLocaleString('en-US')} ${n === 1 ? 'row' : 'rows'}`
  // "not started" only of an attempt that still may: one that ended with no start (it failed
  // while connecting) has its status to say so.
  const took = began
    ? formatBetween(began, last?.completed_at ?? new Date().toISOString())
    : last && isActive(last.status)
      ? 'not started'
      : null
  // The figures in words, for when the card cuts them.
  const figure = [
    ...(read != null ? [rowsText(read)] : []),
    ...(last?.rows_affected != null ? [rowsText(last.rows_affected)] : []),
    ...(took ? [took] : []),
  ].join(' · ')
  return (
    <div
      className={`flow-card${failed ? ' fail' : ''}${running ? ' running' : ''}${held ? ' held' : ''}${ahead ? ' ahead' : ''}`}
    >
      <span className="flow-top">
        <span className="flow-icon">{step.kind === 'PIPELINE' ? <PipelineIcon /> : <SqlIcon />}</span>
        <FullText text={name}>
          {step.kind === 'PIPELINE' && (step.pipeline_status || step.writes_to) ? (
            <Link to={`/pipelines/${step.pipeline_id}`} className="link flow-name">
              {name}
            </Link>
          ) : (
            <span className="flow-name">{name}</span>
          )}
        </FullText>
        {step.status !== undefined && (
          <span className={step.waiting_on ? 'pill waiting' : stepStatusClass(step.status)}>
            {step.waiting_on ? 'Waiting' : stepStatusLabel(step.status)}
          </span>
        )}
        {off && (
          <span className={pipelineStatusClass(step.pipeline_status ?? '')}>
            {statusLabel(step.pipeline_status ?? '')}
          </span>
        )}
      </span>
      <span className="flow-sub">
        <FullText text={meta}>
          <span className="flow-meta">
            {step.kind === 'PIPELINE' && step.writes_to ? (
              <>
                writes <span className="mono">{meta.slice('writes '.length)}</span>
              </>
            ) : (
              meta
            )}
          </span>
        </FullText>
        {last && figure && (last.started_at || last.rows_read != null || last.rows_affected != null) && (
          <FullText text={figure}>
            <span className="flow-figure">
              {read != null && (
                <>
                  <span className="mono">{read.toLocaleString('en-US')}</span> {read === 1 ? 'row' : 'rows'}{' '}
                  ·{' '}
                </>
              )}
              {last.rows_affected != null && (
                <>
                  <span className="mono">{last.rows_affected.toLocaleString('en-US')}</span>{' '}
                  {last.rows_affected === 1 ? 'row' : 'rows'} ·{' '}
                </>
              )}
              {took}
            </span>
          </FullText>
        )}
      </span>
    </div>
  )
}
