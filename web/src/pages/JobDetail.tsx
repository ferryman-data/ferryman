import { useCallback, useEffect, useId, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type Job, type JobRun, type JobRunStep } from '../api/client'
import { useCan, useCanOn } from '../auth/permissions'
import { EditIcon } from '../components/ActionIcons'
import Breadcrumb from '../components/Breadcrumb'
import ConfirmDialog from '../components/ConfirmDialog'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import JobActions from '../components/JobActions'
import Notice from '../components/Notice'
import PageState from '../components/PageState'
import Pagination from '../components/Pagination'
import RefreshButton from '../components/RefreshButton'
import { SkeletonRows } from '../components/Skeleton'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import {
  besideText,
  jobRunActive,
  progressText,
  stepName,
  stepStatusClass,
  heldSteps,
  stepStatusLabel,
  stoppedSteps,
} from '../lib/jobs'
import { useLatestRequest } from '../lib/latest'
import { useListParams } from '../lib/listParams'
import { listStatus } from '../lib/listState'
import {
  exactWhen,
  formatBetween,
  pipelineStatusClass,
  relativeTime,
  shortWhen,
  statusClass,
  statusLabel,
} from '../lib/runs'
import { nextRunText, retryText, scheduleText } from '../lib/schedule'
import { usePolling } from '../lib/usePolling'

// Keyed on the id, so moving between jobs never shows the previous one's runs.
export default function JobDetail() {
  const { id } = useParams<{ id: string }>()
  return <JobPage key={id} id={id} />
}

function JobPage({ id }: { id: string | undefined }) {
  const navigate = useNavigate()
  const [job, setJob] = useState<Job | null>(null)
  const canOn = useCanOn(job ?? {})
  const [runs, setRuns] = useState<JobRun[] | null>(null)
  const [total, setTotal] = useState(0)
  // As on the Runs page: which page the rows on screen answer.
  const [answered, setAnswered] = useState('')
  const url = useListParams()
  const { page, pageSize } = url
  const asking = [page, pageSize].join('|')
  const [error, setErrorFor, errors] = useErrorSlots()
  const beginJobRequest = useLatestRequest()
  const beginRunsRequest = useLatestRequest()
  const groupId = useId()

  // Latest wins for each: polling overlaps with the reloads an action triggers.
  const loadJob = useCallback(() => {
    if (!id) return Promise.resolve()
    const isCurrent = beginJobRequest()
    return api
      .getJob(id)
      .then((j) => {
        if (!isCurrent()) return
        setJob(j)
        setErrorFor('job', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('job', loadFailed('this job', e))
      })
  }, [id, beginJobRequest, setErrorFor])

  const loadRuns = useCallback(() => {
    if (!id) return Promise.resolve()
    const isCurrent = beginRunsRequest()
    return api
      .listJobRuns(id, { limit: pageSize, offset: (page - 1) * pageSize })
      .then((p) => {
        if (!isCurrent()) return
        setRuns(p.items)
        setTotal(p.total)
        setErrorFor('runs', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('runs', loadFailed('its runs', e))
      })
      .finally(() => {
        if (isCurrent()) setAnswered(asking)
      })
  }, [id, page, pageSize, asking, beginRunsRequest, setErrorFor])

  useEffect(() => {
    void loadJob()
  }, [loadJob])
  useEffect(() => {
    void loadRuns()
  }, [loadRuns])

  const refresh = () => Promise.all([loadJob(), loadRuns()])
  usePolling(
    () => void refresh(),
    (runs ?? []).some(jobRunActive) || Boolean(job?.last_run && jobRunActive(job.last_run)),
  )

  if (!job) return <PageState section={{ label: 'Jobs', to: '/jobs' }} error={errors.job ?? null} />

  const stopped = stoppedSteps(job)
  const held = heldSteps(job)
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb trail={[{ label: 'Jobs', to: '/jobs' }, { label: job.name }]} />
          <span className="subtitle">
            <span className={pipelineStatusClass(job.status)}>{statusLabel(job.status)}</span>
            {job.usable === false && (
              <>
                <span className="tag word restricted-tag">Restricted</span>
                <span className="muted small">
                  a connection one of its steps uses is for teams you are not in: you can see it, not change
                  or run it
                </span>
              </>
            )}
          </span>
        </div>
        <JobActions job={job} onChanged={() => void refresh()} onDeleted={() => navigate('/jobs')} labeled>
          {canOn('jobs:update') && (
            <Link to={`/jobs/${job.id}/edit`} className="btn-secondary">
              <EditIcon />
              Edit
            </Link>
          )}
        </JobActions>
      </div>
      {error && <ErrorText>{error}</ErrorText>}
      {stopped.length > 0 && (
        <Notice tone="warn" title="A step's pipeline is not active">
          {stopped.join(', ')}: a run of this job fails when it reaches a pipeline that is paused or disabled.
        </Notice>
      )}
      {held.length > 0 && (
        <Notice tone="warn" title="A step's pipeline is paused">
          {held.join(', ')}: a run of this job waits there until the pipeline is resumed. The steps beside it
          run, and the step after them starts once every one of them has finished.
        </Notice>
      )}

      <div className="card job-card">
        {job.description && <p className="muted">{job.description}</p>}
        <h2 id={`${groupId}-steps`} className="label">
          Steps
        </h2>
        <ol className="job-steps" aria-labelledby={`${groupId}-steps`}>
          {job.steps.map((step, i) => (
            <li key={i}>
              <span className="job-step-n mono" aria-hidden="true">
                {i + 1}
              </span>
              <div className="job-step-body">
                <div className="job-step-head">
                  {step.kind === 'PIPELINE' ? (
                    <>
                      <span className="tag word">Pipeline</span>
                      <Link to={`/pipelines/${step.pipeline_id}`} className="link">
                        {step.pipeline_name}
                      </Link>
                      {step.pipeline_status && step.pipeline_status !== 'ACTIVE' && (
                        <span className={pipelineStatusClass(step.pipeline_status)}>
                          {statusLabel(step.pipeline_status)}
                        </span>
                      )}
                      {besideText(job.steps, i) && (
                        <span className="muted small">{besideText(job.steps, i)}</span>
                      )}
                    </>
                  ) : (
                    <>
                      <span className="tag word">SQL</span>
                      <span>{step.name}</span>
                      <span className="muted small">
                        on {step.connection_name} ·{' '}
                        {step.max_retries
                          ? retryText(step.max_retries, step.retry_delay_seconds ?? 60)
                          : 'never retried'}
                        {besideText(job.steps, i) && ` · ${besideText(job.steps, i)}`}
                      </span>
                    </>
                  )}
                </div>
                {step.kind === 'SQL' && <pre className="err-detail">{step.statement}</pre>}
              </div>
            </li>
          ))}
        </ol>
        <h2 id={`${groupId}-schedule`} className="label">
          Schedule
        </h2>
        <dl className="kv" aria-labelledby={`${groupId}-schedule`}>
          <div>
            <dt>Runs</dt>
            <dd>{scheduleText(job.schedule_type, job.schedule_config, true)}</dd>
          </div>
          {job.next_run_at && (
            <div>
              <dt>Next run</dt>
              <dd>
                {nextRunText({ at: job.next_run_at, attempt: 1, kind: 'scheduled' }, new Date())}
                <span className="muted small"> · {exactWhen(job.next_run_at)}</span>
              </dd>
            </div>
          )}
        </dl>
      </div>

      <h2 className="label">Runs</h2>
      <div className="list-card">
        <div className="table-filters">
          <div className="list-actions">
            <RefreshButton what="runs" onRefresh={refresh} />
          </div>
        </div>
        <JobRunsTable
          runs={runs}
          error={errors.runs ?? null}
          refreshing={runs !== null && answered !== asking}
          onCanceled={() => void refresh()}
        />
        <Pagination
          page={page}
          pageSize={pageSize}
          total={total}
          busy={runs !== null && answered !== asking}
          onPage={(n) => url.set({ page: n })}
          onPageSize={(n) => url.set({ size: n, page: null })}
        />
      </div>
    </div>
  )
}

function JobRunsTable({
  runs,
  error,
  refreshing,
  onCanceled,
}: {
  runs: JobRun[] | null
  error: string | null
  refreshing: boolean
  onCanceled: () => void
}) {
  const [open, setOpen] = useState<string | null>(null)
  const [canceling, setCanceling] = useState<JobRun | null>(null)
  const [busy, setBusy] = useState(false)
  const [cancelError, setCancelError] = useState<string | null>(null)

  const confirmCancel = async (run: JobRun) => {
    setBusy(true)
    setCancelError(null)
    try {
      await api.cancelJobRun(run.id)
      setCanceling(null)
      onCanceled()
    } catch (e) {
      setCancelError(e instanceof Error ? e.message : 'Cancel failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div className="table-scroll">
        <table className="grid" aria-busy={refreshing || undefined}>
          <thead>
            <tr>
              <th>Status</th>
              <th className="grow">Result</th>
              <th>Started</th>
              <th className="opt-col card-hide">Duration</th>
            </tr>
          </thead>
          <tbody>
            {(runs ?? []).map((r) => (
              <JobRunRows
                key={r.id}
                run={r}
                isOpen={open === r.id}
                onToggle={() => setOpen(open === r.id ? null : r.id)}
                onCancel={jobRunActive(r) ? () => setCanceling(r) : undefined}
              />
            ))}
            {listStatus(runs, error) === 'loading' && <SkeletonRows />}
            {listStatus(runs, error) === 'empty' && (
              <EmptyRow colSpan={4} title="No runs yet">
                Run it now, or wait for its schedule.
              </EmptyRow>
            )}
          </tbody>
        </table>
      </div>
      {canceling && (
        <ConfirmDialog
          title="Cancel job run"
          body="The step it is on, and each step running beside it, is canceled and no later step starts. A pipeline's merge, or SQL, that has already started on the destination may still complete."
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

function JobRunRows({
  run: r,
  isOpen,
  onToggle,
  onCancel,
}: {
  run: JobRun
  isOpen: boolean
  onToggle: () => void
  onCancel?: () => void
}) {
  // By the run's own `usable` (the steps it was queued with), which is what the API asks to
  // cancel it; its job's may differ once the job is edited.
  const canOn = useCanOn(r)
  return (
    <>
      <tr className="clickable" onClick={onToggle}>
        <td>
          <button
            type="button"
            className="row-toggle"
            aria-expanded={isOpen}
            aria-controls={`job-run-${r.id}`}
            onClick={(e) => {
              e.stopPropagation()
              onToggle()
            }}
          >
            <span className={statusClass(r.status)}>{statusLabel(r.status)}</span>
          </button>
        </td>
        <td className="grow reason" data-label="Result">
          {progressText(r) ??
            r.error_message ??
            `${r.steps.length} ${r.steps.length === 1 ? 'step' : 'steps'} succeeded`}
        </td>
        <td className="when" data-label="Started">
          {shortWhen(r.queued_at)}
          {r.scheduled_for === null && <span className="muted small when-note">run by hand</span>}
        </td>
        <td className="opt-col card-hide">
          {formatBetween(r.queued_at, r.completed_at ?? new Date().toISOString())}
        </td>
      </tr>
      {isOpen && (
        <tr id={`job-run-${r.id}`}>
          <td colSpan={4}>
            <div className="row-open">
              <div className="row-detail">
                <ol className="job-steps">
                  {r.steps.map((step, i) => (
                    <RunStep key={i} n={i + 1} step={step} beside={besideText(r.steps, i)} />
                  ))}
                </ol>
                <div className="meta">
                  job run {r.id} · queued {exactWhen(r.queued_at)}
                  {r.completed_at && ` · ended ${exactWhen(r.completed_at)}`}
                </div>
                {onCancel && canOn('jobs:operate') && (
                  <div>
                    <button type="button" className="danger" onClick={onCancel}>
                      Cancel run
                    </button>
                  </div>
                )}
              </div>
            </div>
          </td>
        </tr>
      )}
    </>
  )
}

function RunStep({ n, step, beside }: { n: number; step: JobRunStep; beside: string | null }) {
  const can = useCan()
  return (
    <li>
      <span className="job-step-n mono" aria-hidden="true">
        {n}
      </span>
      <div className="job-step-body">
        <div className="job-step-head">
          <span className={stepStatusClass(step.status)}>{stepStatusLabel(step.status)}</span>
          <span className="tag word">{step.kind === 'PIPELINE' ? 'Pipeline' : 'SQL'}</span>
          <span>{stepName(step)}</span>
          {step.kind === 'SQL' && <span className="muted small">on {step.connection_name}</span>}
          {beside && <span className="muted small">{beside}</span>}
          {step.waiting_on && <span className="muted small">Waiting: {step.waiting_on}</span>}
          {/* Its runs, with their stages, counts and whole errors, are the Runs page's. */}
          {step.kind === 'PIPELINE' && step.attempts.length > 0 && can('runs:view') && (
            <Link to={`/runs?pipeline=${step.pipeline_id}`} className="link small">
              Its runs
            </Link>
          )}
        </div>
        {step.attempts.map((a) => (
          <div key={a.attempt} className="job-attempt">
            <span className="muted small">
              {step.attempts.length > 1 &&
                `Attempt ${a.attempt}: ${stepStatusLabel(a.status).toLowerCase()} · `}
              {a.started_at
                ? `started ${exactWhen(a.started_at)}`
                : a.scheduled_for && a.status === 'QUEUED'
                  ? `waits until ${exactWhen(a.scheduled_for)}`
                  : `queued ${relativeTime(a.queued_at)}`}
              {a.started_at && a.completed_at && ` · took ${formatBetween(a.started_at, a.completed_at)}`}
              {a.rows_affected !== null && ` · ${a.rows_affected.toLocaleString('en-US')} rows affected`}
            </span>
            {a.error_message && <p className="err-headline">{a.error_message}</p>}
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
