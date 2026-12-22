import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type Run } from '../api/client'
import { useCan } from '../auth/permissions'
import {
  exactWhen,
  errorHeadline,
  formatBetween,
  formatDuration,
  isActive,
  isRetryable,
  retryLine,
  shownStatus,
  shownStatusClass,
  waitingLine,
  shortWhen,
  statusLabel,
} from '../lib/runs'
import ConfirmDialog from './ConfirmDialog'
import { listStatus } from '../lib/listState'
import SchemaChangeLine from './SchemaChangeLine'
import { sourceStatsLines } from '../lib/sourceStats'
import { leaving } from '../lib/useLeave'
import StageProgress from './StageProgress'
import { FullText } from './Tooltip'
import EmptyRow from './EmptyRow'
import { SkeletonRows } from './Skeleton'
import TableScroll from './TableScroll'

interface Props {
  // null until the first response; the page shows a load error itself.
  runs: Run[] | null
  error?: string | null
  // The rows are kept while another page or filter of them is read.
  refreshing?: boolean
  // Shows each run's pipeline (the server's pipeline_name), linked for someone who may open it.
  showPipeline?: boolean
  // Supplying it offers Cancel on active runs; called after a run is canceled.
  onCanceled?: () => void
  // Passed while a filter is set: an empty result then means "nothing matches", not "no runs".
  onClearFilters?: () => void
  // What an empty list says in place of "No runs yet", when the page knows more (the Overview's
  // window): its words, and a way on.
  empty?: { title: string; note?: string; clear?: { label: string; onClick: () => void } }
  // A run to show opened from the start: the one a schema change was found by.
  openId?: string | null
}

// A row count as every other count on screen shows one: 1,234,567.
function count(n: number | null | undefined): string | null {
  return n ? n.toLocaleString('en-US') : null
}

export default function RunsTable({
  runs,
  error = null,
  refreshing = false,
  showPipeline = false,
  onCanceled,
  onClearFilters,
  empty,
  openId = null,
}: Props) {
  const [open, setOpen] = useState<string | null>(openId)
  const [canceling, setCanceling] = useState<Run | null>(null)
  const [busy, setBusy] = useState(false)
  const [cancelError, setCancelError] = useState<string | null>(null)

  const confirmCancel = async (run: Run) => {
    setBusy(true)
    setCancelError(null)
    try {
      await api.cancelRun(run.id)
      setCanceling(null)
      onCanceled?.()
    } catch (e) {
      setCancelError(e instanceof Error ? e.message : 'Cancel failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <TableScroll>
        <table className="grid" aria-busy={refreshing || undefined}>
          <thead>
            <tr>
              {showPipeline && <th className="grow">Pipeline</th>}
              {/* The job that started the run. On a phone's cards it is said under the pipeline's
                  name instead, where the card's heading is. */}
              {showPipeline && <th className="card-hide">Job</th>}
              {/* Without a pipeline column the status takes the spare width: a table with no
                  .grow column had its columns spread evenly across it. */}
              <th className={showPipeline ? undefined : 'grow'}>Status</th>
              <th>Started</th>
              <th className="opt-col card-hide">Duration</th>
              <th className="num">Extract</th>
              <th className="num">Write</th>
              <th className="num opt-col card-hide">Skip</th>
            </tr>
          </thead>
          <tbody>
            {(runs ?? []).map((r) => (
              <RunRows
                key={r.id}
                run={r}
                showPipeline={showPipeline}
                isOpen={open === r.id}
                onToggle={() => setOpen(open === r.id ? null : r.id)}
                onCancel={onCanceled && isActive(r.status) ? () => setCanceling(r) : undefined}
              />
            ))}
            {listStatus(runs, error) === 'loading' && <SkeletonRows />}
            {listStatus(runs, error) === 'empty' &&
              (empty ? (
                <EmptyRow colSpan={showPipeline ? 8 : 6} title={empty.title} clear={empty.clear}>
                  {empty.note}
                </EmptyRow>
              ) : onClearFilters ? (
                <EmptyRow
                  colSpan={showPipeline ? 8 : 6}
                  title="No runs match these filters"
                  clear={{ label: 'Clear filters', onClick: onClearFilters }}
                />
              ) : (
                <EmptyRow colSpan={showPipeline ? 8 : 6} title="No runs yet" />
              ))}
          </tbody>
        </table>
      </TableScroll>
      {canceling && (
        <ConfirmDialog
          title="Cancel run"
          body="The run stops at its next step. A merge that has already started still completes."
          confirmLabel="Cancel this run"
          busy={busy}
          error={cancelError}
          onConfirm={() => void confirmCancel(canceling)}
          onCancel={() => {
            setCanceling(null)
            setCancelError(null)
          }}
        />
      )}
    </>
  )
}

function RunRows({
  run: r,
  showPipeline,
  isOpen,
  onToggle,
  onCancel,
}: {
  run: Run
  showPipeline?: boolean
  isOpen: boolean
  onToggle: () => void
  onCancel?: () => void
}) {
  const can = useCan()
  const cols = showPipeline ? 8 : 6
  const headline = r.error_message ? errorHeadline(r.error_message) : null
  // One or the other: a failed run says whether it is retried, a queued one what it waits on.
  const verdict = retryLine(r) ?? waitingLine(r)
  return (
    <>
      <tr className="clickable" onClick={onToggle}>
        {showPipeline && (
          <FullText text={r.pipeline_name}>
            <td className="pipeline-cell grow">
              {/* The pipeline's page needs pipelines:view, which runs:view doesn't imply. */}
              {can('pipelines:view') ? (
                <Link
                  to={`/pipelines/${r.pipeline_id}`}
                  className="link"
                  onClick={(e) => e.stopPropagation()}
                >
                  {r.pipeline_name}
                </Link>
              ) : (
                r.pipeline_name
              )}
              {r.job && (
                <span className="muted small job-note">
                  job <JobName run={r} />
                </span>
              )}
            </td>
          </FullText>
        )}
        {showPipeline &&
          (r.job ? (
            <FullText text={r.job.name}>
              <td className="job-cell card-hide">
                <JobName run={r} />
              </td>
            </FullText>
          ) : (
            <td className="job-cell card-hide muted">—</td>
          ))}
        <td className={showPipeline ? undefined : 'grow'} data-label={showPipeline ? 'Status' : undefined}>
          <button
            type="button"
            className="row-toggle"
            aria-expanded={isOpen}
            aria-controls={`run-${r.id}`}
            onClick={(e) => {
              e.stopPropagation()
              onToggle()
            }}
          >
            {/* As shown: a queued run a paused or disabled connection holds says that, not Queued. */}
            <span className={shownStatusClass(r)}>{statusLabel(shownStatus(r))}</span>
          </button>
          <StageProgress status={r.status} />
          {r.schema_changes && r.schema_changes.length > 0 && (
            <span className="tag word tone-violet schema-mark">Schema changed</span>
          )}
          {isRetryable(r.status) && (
            <span className="muted small">
              {' '}
              · attempt {r.attempt}
              {r.max_attempts != null && ` of ${r.max_attempts}`}
            </span>
          )}
        </td>
        <td className="when" data-label="Started">
          {r.started_at ? (
            shortWhen(r.started_at)
          ) : (
            // No start to show: the time it was queued, said to be that, and whether a start is
            // still coming. In grey with one small word it read as a start time. A run gets its
            // start when it begins reading: one that failed while connecting was claimed, so only
            // a canceled one "never started".
            <>
              {shortWhen(r.queued_at)}
              <span className="muted small when-note">
                {isActive(r.status)
                  ? 'queued, not started yet'
                  : r.status === 'CANCELED'
                    ? 'queued, never started'
                    : 'queued, ended before it began reading'}
              </span>
            </>
          )}
        </td>
        <td className="opt-col card-hide">{formatDuration(r)}</td>
        {/* A zero is real only once every phase was reached, i.e. the run succeeded; the counts
            default to 0, so for any other run it says nothing and stays a dash. Skipped is a
            dash at zero regardless: a column of zeros on every run is noise. */}
        <td className="num" data-label="Extract">
          {count(r.records_extracted) ?? (r.status === 'SUCCEEDED' ? 0 : '—')}
        </td>
        <td className="num" data-label="Write">
          {count(r.records_written) ?? (r.status === 'SUCCEEDED' ? 0 : '—')}
        </td>
        <td className="num opt-col card-hide">{count(r.records_skipped) ?? '—'}</td>
      </tr>
      {isOpen && (
        <tr id={`run-${r.id}`} ref={leaving}>
          <td colSpan={cols}>
            <div className="row-open">
              <div className="row-detail">
                {(headline || verdict) && (
                  <div className="triage">
                    {headline && <p className="err-headline">{headline}</p>}
                    {verdict && <p className="muted small">{verdict}</p>}
                  </div>
                )}
                <div className="phases">
                  <div>
                    <span className="k">Queued</span>
                    <span className="v">{exactWhen(r.queued_at)}</span>
                  </div>
                  <div>
                    <span className="k">Started</span>
                    <span className="v">{exactWhen(r.started_at)}</span>
                    <Phase from={r.queued_at} to={r.started_at} label="queue wait" />
                  </div>
                  <div>
                    <span className="k">Staged</span>
                    <span className="v">{exactWhen(r.staged_at)}</span>
                    <Phase from={r.started_at} to={r.staged_at} label="extract + stage" />
                  </div>
                  <div>
                    <span className="k">Completed</span>
                    <span className="v">{exactWhen(r.completed_at)}</span>
                    <Phase from={r.staged_at} to={r.completed_at} label="merge" />
                  </div>
                </div>
                <div className="meta">
                  run {r.id} · worker {r.worker_id ?? '—'} · attempt {r.attempt}
                  {r.job_run_id && (
                    <>
                      {' · a step of '}
                      {r.job && can('jobs:view') ? (
                        <Link to={`/jobs/${r.job.id}/runs/${r.job_run_id}`} className="link">
                          a run of the job {r.job.name}
                        </Link>
                      ) : (
                        `the job ${r.job?.name ?? 'since deleted'}`
                      )}
                    </>
                  )}
                </div>
                <RunCopies run={r} />
                {onCancel && (
                  <div>
                    <button type="button" className="btn-ghost danger" onClick={onCancel}>
                      Cancel run
                    </button>
                  </div>
                )}
                {r.schema_changes && r.schema_changes.length > 0 && (
                  <div>
                    <div className="sect">Schema changes</div>
                    <ul className="schema-changes">
                      {r.schema_changes.map((c) => (
                        <li key={`${c.column}-${c.change}`}>
                          <SchemaChangeLine change={c} />
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {r.source_stats != null && sourceStatsLines(r.source_stats).length > 0 && (
                  <div>
                    <div className="sect">Source when this run read it</div>
                    <ul className="schema-changes">
                      {sourceStatsLines(r.source_stats).map((line) => (
                        <li key={line}>{line}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {r.checkpoint_data != null && (
                  <div>
                    <div className="sect">Checkpoint</div>
                    <pre className="err-detail">{JSON.stringify(r.checkpoint_data, null, 2)}</pre>
                  </div>
                )}
                {r.error_message && r.error_message.trim() !== headline && (
                  <details className="err-more">
                    <summary>Details</summary>
                    <pre className="err-detail">{r.error_message}</pre>
                  </details>
                )}
              </div>
            </div>
          </td>
        </tr>
      )}
    </>
  )
}

// The job that started a run, as its opened row names it: a link to that job run for someone
// who may view jobs.
function JobName({ run }: { run: Run }) {
  const can = useCan()
  if (!run.job) return null
  return run.job_run_id && can('jobs:view') ? (
    <Link
      to={`/jobs/${run.job.id}/runs/${run.job_run_id}`}
      className="link"
      onClick={(e) => e.stopPropagation()}
    >
      {run.job.name}
    </Link>
  ) : (
    run.job.name
  )
}

// Triage ends with the run's id in a log search or its error in a ticket (#291): both were
// select-by-hand. The outcome is said beside the buttons, in a status that is there from the
// start, as the new key dialog says its own.
function RunCopies({ run }: { run: Run }) {
  const [said, setSaid] = useState('')
  const copy = async (what: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setSaid(`${what} copied to the clipboard.`)
    } catch {
      setSaid(`Could not copy the ${what.toLowerCase()}. Select it and copy it.`)
    }
  }
  return (
    <div className="run-copies">
      <button type="button" className="link" onClick={() => void copy('Run id', run.id)}>
        Copy run id
      </button>
      {run.error_message && (
        <button type="button" className="link" onClick={() => void copy('Error', run.error_message ?? '')}>
          Copy error
        </button>
      )}
      <span role="status" className="muted small">
        {said}
      </span>
    </div>
  )
}

// A phase the run never reached has no duration, so it gets no label either.
function Phase({ from, to, label }: { from: string | null; to: string | null; label: string }) {
  const span = formatBetween(from, to)
  return span === '—' ? null : (
    <span className="d">
      {span} {label}
    </span>
  )
}
