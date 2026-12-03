import { Link } from 'react-router-dom'
import type { JobRun, JobRunStep } from '../api/client'
import { useCan } from '../auth/permissions'
import { STEP_KIND_TAG, besideText, shownValue, stepName, stepPill, stepStatusLabel } from '../lib/jobs'
import { exactWhen, formatBetween, relativeTime } from '../lib/runs'
import { placeText } from '../lib/target'

// A job run's steps, numbered in the order they ran, each with its attempts: when, how long, the
// rows it moved and its error. A pipeline step's runs, with their stages and whole errors, are the
// Runs page's, narrowed to this job run.
export default function JobRunSteps({ run, labelledBy }: { run: JobRun; labelledBy: string }) {
  return (
    <ol className="job-steps" aria-labelledby={labelledBy}>
      {run.steps.map((step, i) => (
        <RunStep
          key={i}
          n={i + 1}
          runId={run.id}
          step={step}
          beside={besideText(run.steps, i)}
          // Left out of the group a retry began at: it had finished in the run retried.
          finishedBefore={i + 1 >= (run.start_step ?? 1)}
        />
      ))}
    </ol>
  )
}

const rows = (n: number, what: string) => `${n.toLocaleString('en-US')} ${n === 1 ? 'row' : 'rows'} ${what}`

function RunStep({
  n,
  runId,
  step,
  beside,
  finishedBefore,
}: {
  n: number
  runId: string
  step: JobRunStep
  beside: string | null
  finishedBefore: boolean
}) {
  const can = useCan()
  return (
    <li>
      <span className="job-step-n mono" aria-hidden="true">
        {n}
      </span>
      <div className="job-step-body">
        <div className="job-step-head">
          <span className={stepPill(step).className}>{stepPill(step).label}</span>
          <span className={STEP_KIND_TAG[step.kind]}>{step.kind === 'PIPELINE' ? 'Pipeline' : 'SQL'}</span>
          {step.kind === 'PIPELINE' && step.writes_to ? (
            <Link to={`/pipelines/${step.pipeline_id}`} className="link">
              {stepName(step)}
            </Link>
          ) : (
            <span>{stepName(step)}</span>
          )}
          {step.kind === 'SQL' && <span className="muted small">on {step.connection_name}</span>}
          {step.kind === 'PIPELINE' && step.reads_from && step.writes_to && (
            <span className="muted small">
              {placeText(step.reads_from.namespace, step.reads_from.table, step.reads_from.separator)} to{' '}
              {placeText(step.writes_to.namespace, step.writes_to.table, step.writes_to.separator)}
            </span>
          )}
          {beside && <span className="muted small">{beside}</span>}
          {step.waiting_on && <span className="muted small">Waiting: {step.waiting_on}</span>}
          {step.kind === 'PIPELINE' && step.attempts.length > 0 && can('runs:view') && (
            <Link to={`/runs?job_run=${runId}&pipeline=${step.pipeline_id}`} className="link small">
              {step.attempts.length === 1 ? 'Its run' : `Its ${step.attempts.length} runs`}
            </Link>
          )}
        </div>
        {step.status === 'SKIPPED' && (
          <span className="muted small">
            {finishedBefore
              ? 'Not part of this run: it had finished in the run this one retries.'
              : 'Not part of this run: it began at a later step.'}
          </span>
        )}
        {step.attempts.map((a) => (
          // A capped step's parts are each attempt 1, so its run is what tells them apart.
          <div key={a.run_id ?? a.attempt} className="job-attempt">
            <span className="muted small">
              {step.attempts.length > 1 &&
                `Attempt ${a.attempt}: ${stepStatusLabel(a.status).toLowerCase()} · `}
              {a.started_at
                ? `started ${exactWhen(a.started_at)}`
                : a.scheduled_for && a.status === 'QUEUED'
                  ? `waits until ${exactWhen(a.scheduled_for)}`
                  : `queued ${relativeTime(a.queued_at)}`}
              {a.started_at && a.completed_at && ` · took ${formatBetween(a.started_at, a.completed_at)}`}
              {a.started_at && a.rows_read != null && ` · ${rows(a.rows_read, 'read')}`}
              {a.started_at && a.rows_written != null && `, ${rows(a.rows_written, 'written')}`}
              {a.rows_affected != null && ` · ${rows(a.rows_affected, 'affected')}`}
            </span>
            {/* A database's own words keep their lines: a SQL error points at its place with them. */}
            {a.error_message &&
              (step.kind === 'SQL' ? (
                <pre className="err-detail">{a.error_message}</pre>
              ) : (
                <p className="err-headline">{a.error_message}</p>
              ))}
            {/* What this attempt handed its database for each value its text names. */}
            {a.parameters && a.parameters.length > 0 && (
              <details className="err-more">
                <summary>
                  {step.attempts.length > 1 ? `Values of attempt ${a.attempt}` : 'Values it ran with'}
                </summary>
                <pre className="err-detail">
                  {a.parameters.map((p) => `{{ ${p.name} }} = ${shownValue(p.value)}`).join('\n')}
                </pre>
              </details>
            )}
            {a.error_hidden && (
              <p className="muted small">
                Its error is shown only to someone who may use {step.connection_name ?? 'its connection'}.
              </p>
            )}
          </div>
        ))}
        {step.kind === 'SQL' && (
          <details className="err-more">
            <summary>SQL</summary>
            <pre className="err-detail">{step.statement}</pre>
          </details>
        )}
      </div>
    </li>
  )
}
