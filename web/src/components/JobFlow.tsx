import { Link } from 'react-router-dom'
import type { JobRunStep, JobStep } from '../api/client'
import { groupsOf, stepName, stepStatusClass, stepStatusLabel } from '../lib/jobs'
import { formatBetween, pipelineStatusClass, statusLabel } from '../lib/runs'
import { placeText } from '../lib/target'
import { PipelineIcon, SqlIcon } from './ActionIcons'

type FlowStep = JobStep & Partial<Pick<JobRunStep, 'status' | 'attempts' | 'waiting_on'>>

const FAILED = new Set(['FAILED', 'CONFIG_ERROR'])

// A job's steps as they run: a column per group, left to right, the steps of a group one under
// another, in Data flow's card language. An ordered list of groups, each a list of its steps, so
// the order is the markup's and the arrows between columns are decoration. Given a run's steps it
// shows how each went; given a job's, a pipeline that is not active. Below 640px the columns
// stack, top to bottom.
export default function JobFlow({ steps, label }: { steps: FlowStep[]; label: string }) {
  return (
    <ol className="job-flow" aria-label={label}>
      {groupsOf(steps).map(([first, end], g) => (
        <li key={first} className="job-flow-group">
          {g > 0 && (
            <svg className="job-flow-arrow" viewBox="0 0 32 12" aria-hidden="true">
              <path d="M1 6h28M25 2l4.5 4-4.5 4" />
            </svg>
          )}
          <div className="job-flow-col">
            <span className="job-flow-head">
              {end - first === 1
                ? `Step ${first + 1}`
                : `Steps ${first + 1} ${end - first === 2 ? 'and' : 'to'} ${end}, together`}
            </span>
            <ul>
              {steps.slice(first, end).map((step, i) => (
                <li key={first + i}>
                  <FlowCard step={step} />
                </li>
              ))}
            </ul>
          </div>
        </li>
      ))}
    </ol>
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
  return (
    <div className={`lineage-card${failed ? ' fail' : ''}${held ? ' held' : ''}`}>
      <span className="lineage-name">
        <span className="lineage-icon">{step.kind === 'PIPELINE' ? <PipelineIcon /> : <SqlIcon />}</span>
        {step.kind === 'PIPELINE' && (step.pipeline_status || step.writes_to) ? (
          <Link to={`/pipelines/${step.pipeline_id}`} className="link">
            {stepName(step)}
          </Link>
        ) : (
          <span>{stepName(step)}</span>
        )}
      </span>
      <span className="lineage-sub">
        <span className="lineage-meta">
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
          {step.kind === 'SQL' ? (
            <span>SQL on {step.connection_name ?? 'a deleted connection'}</span>
          ) : step.writes_to ? (
            <span>
              writes{' '}
              <span className="mono">
                {placeText(step.writes_to.namespace, step.writes_to.table, step.writes_to.separator)}
              </span>
            </span>
          ) : (
            <span>Pipeline</span>
          )}
        </span>
        {last && (last.started_at || last.rows_read != null || last.rows_affected != null) && (
          <span className="lineage-figure">
            {read != null && (
              <>
                <span className="mono">{read.toLocaleString('en-US')}</span> {read === 1 ? 'row' : 'rows'}{' '}
                read ·{' '}
              </>
            )}
            {last.rows_affected != null && (
              <>
                <span className="mono">{last.rows_affected.toLocaleString('en-US')}</span>{' '}
                {last.rows_affected === 1 ? 'row' : 'rows'} affected ·{' '}
              </>
            )}
            {began ? formatBetween(began, last.completed_at ?? new Date().toISOString()) : 'not started'}
          </span>
        )}
      </span>
    </div>
  )
}
