import { useCallback, useEffect, useId, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type Job, type JobRun as JobRunData } from '../api/client'
import { useCanOn } from '../auth/permissions'
import { RestartIcon } from '../components/ActionIcons'
import Breadcrumb from '../components/Breadcrumb'
import BusyLabel from '../components/BusyLabel'
import ConfirmDialog from '../components/ConfirmDialog'
import ErrorText from '../components/ErrorText'
import Figure from '../components/Figure'
import JobFlow from '../components/JobFlow'
import JobPageSkeleton, { FlowSkeleton } from '../components/JobPageSkeleton'
import JobRunSteps from '../components/JobRunSteps'
import Notice from '../components/Notice'
import PageState from '../components/PageState'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import {
  firstRunStep,
  jobRunActive,
  jobRunStatus,
  progressText,
  retryText,
  shownValue,
  stepName,
} from '../lib/jobs'
import { useLatestRequest } from '../lib/latest'
import { exactWhen, formatBetween, relativeTime, shortWhen } from '../lib/runs'
import { usePolling } from '../lib/usePolling'
import { useToast } from '../toast/ToastContext'

// Keyed on the run, so moving from a run to its retry never shows the old one's steps.
export default function JobRun() {
  const { id, runId } = useParams<{ id: string; runId: string }>()
  return <JobRunPage key={runId} jobId={id} runId={runId} />
}

function JobRunPage({ jobId, runId }: { jobId: string | undefined; runId: string | undefined }) {
  const navigate = useNavigate()
  const toast = useToast()
  const [run, setRun] = useState<JobRunData | null>(null)
  // The job as it is now: a retry is a run of it, so whether it may be retried is the job's
  // `usable`, while canceling this run is the run's own. Until the job has answered nobody is
  // offered a retry: an unknown `usable` is not a yes.
  const [job, setJob] = useState<Job | null>(null)
  const canOnRun = useCanOn(run ?? {})
  const canOnJob = useCanOn(job ?? {})
  const [error, setErrorFor, errors] = useErrorSlots()
  const beginRunRequest = useLatestRequest()
  const [canceling, setCanceling] = useState(false)
  const [busy, setBusy] = useState(false)
  const [cancelError, setCancelError] = useState<string | null>(null)
  const headingId = useId()

  const loadRun = useCallback(() => {
    if (!runId) return Promise.resolve()
    const isCurrent = beginRunRequest()
    return api
      .getJobRun(runId)
      .then((r) => {
        if (!isCurrent()) return
        setRun(r)
        setErrorFor('run', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('run', loadFailed('this job run', e))
      })
  }, [runId, beginRunRequest, setErrorFor])

  useEffect(() => {
    void loadRun()
  }, [loadRun])
  useEffect(() => {
    if (!jobId) return
    let live = true
    api
      .getJob(jobId)
      .then((j) => live && setJob(j))
      .catch((e) => live && setErrorFor('job', loadFailed('its job', e)))
    return () => {
      live = false
    }
  }, [jobId, setErrorFor])

  usePolling(() => void loadRun(), Boolean(run && jobRunActive(run)))

  const section = { label: 'Jobs', to: '/jobs' }
  if (!run)
    return errors.run ? (
      <PageState section={section} error={errors.run} />
    ) : (
      // No buttons: whether a run can be canceled or retried is its own answer.
      <JobPageSkeleton buttons={0} figures={3}>
        <div className="card job-card">
          <h2 className="label">Flow</h2>
          <FlowSkeleton />
          <h2 className="label">Steps</h2>
          {[0, 1, 2].map((i) => (
            <div key={i} className="sk-pair">
              <span className="skeleton" />
              <span className="skeleton" />
            </div>
          ))}
        </div>
      </JobPageSkeleton>
    )

  const confirmCancel = async () => {
    setBusy(true)
    setCancelError(null)
    try {
      const canceled = await api.cancelJobRun(run.id)
      // A poll asked before the cancel can answer after it, still saying Running: let go of it.
      beginRunRequest()
      setRun(canceled)
      setCanceling(false)
    } catch (e) {
      setCancelError(e instanceof Error ? e.message : 'Cancel failed')
    } finally {
      setBusy(false)
    }
  }

  // The server decides whether it can be retried (`can_retry`), and says why not when asked.
  const retry = async () => {
    setBusy(true)
    try {
      const again = await api.retryJobRun(run.id)
      toast.success(`${run.job_name}: retry started`)
      navigate(`/jobs/${run.job_id}/runs/${again.id}`)
    } catch (e) {
      toast.error(`${run.job_name}: ${e instanceof Error ? e.message : 'Retry failed'}`)
      void loadRun()
    } finally {
      setBusy(false)
    }
  }

  const shown = jobRunStatus(run)
  const active = jobRunActive(run)
  const stoppedAt = run.steps.findIndex((s) => s.status === 'FAILED' || s.status === 'CONFIG_ERROR')
  const began = firstRunStep(run)
  // A run from a step leaves steps out, so what succeeded is counted, never the run's length.
  const done = run.steps.filter((s) => s.status === 'SUCCEEDED').length
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb
            trail={[
              section,
              { label: run.job_name, to: `/jobs/${run.job_id}` },
              { label: `Run of ${shortWhen(run.queued_at)}` },
            ]}
          />
          <span className="subtitle">
            <span className={shown.className}>{shown.label}</span>
            <span className="muted small">
              {progressText(run) ?? run.error_message ?? `${done} ${done === 1 ? 'step' : 'steps'} succeeded`}
            </span>
          </span>
        </div>
        <div className="row-actions">
          {active && canOnRun('jobs:operate') && (
            <button
              type="button"
              className="btn-secondary danger"
              disabled={busy}
              onClick={() => setCanceling(true)}
            >
              Cancel run
            </button>
          )}
          {run.can_retry && job && canOnJob('jobs:operate') && (
            <button type="button" className="btn" disabled={busy} onClick={() => void retry()}>
              <BusyLabel busy={busy} doing="Starting…">
                <RestartIcon />
                {stoppedAt >= 0 ? 'Retry from failed step' : `Retry from step ${run.retry_step ?? 1}`}
              </BusyLabel>
            </button>
          )}
        </div>
      </div>
      {error && <ErrorText>{error}</ErrorText>}
      {active && run.waiting_since && (
        <Notice tone="warn" title={`Waiting since ${shortWhen(run.waiting_since)}`}>
          {run.steps
            .filter((s) => s.waiting_on)
            .map((s) => `${stepName(s)}: ${s.waiting_on}`)
            .join('. ') || 'A step waits on something only a person can end'}
          . The run goes on by itself once that is put right; no later step starts until then.
        </Notice>
      )}
      {run.can_retry && (
        <Notice tone="info" title="This run can be retried from where it stopped">
          A retry is a new run of the job as it is now: fix the step first if it needs fixing.{' '}
          {retryText(run)}
        </Notice>
      )}

      <div className="card job-figures">
        <div className="figure-strip">
          <Figure name="Started" note={run.scheduled_for === null ? 'run by hand' : 'by its schedule'}>
            {exactWhen(run.queued_at)}
          </Figure>
          <Figure
            name={active ? 'Running for' : 'Took'}
            note={run.completed_at ? `ended ${relativeTime(run.completed_at)}` : undefined}
          >
            {formatBetween(run.queued_at, run.completed_at ?? new Date().toISOString())}
          </Figure>
          <Figure name="Steps">
            {done} of {run.steps.length} succeeded
          </Figure>
          {(began > 1 || run.retry_of) && (
            <Figure name="Began at" note={run.retry_of ? undefined : 'started from a step'}>
              Step {began}
              {run.retry_of && (
                <>
                  {', a retry of '}
                  <Link to={`/jobs/${run.job_id}/runs/${run.retry_of}`} className="link">
                    an earlier run
                  </Link>
                </>
              )}
            </Figure>
          )}
        </div>
      </div>

      <div className="card job-card">
        <h2 className="label">Flow</h2>
        <JobFlow steps={run.steps} label="This run's steps, in the order they run" />
        <h2 id={headingId} className="label">
          Steps
        </h2>
        <JobRunSteps run={run} labelledBy={headingId} />
        {run.parameters && run.parameters.length > 0 && (
          <div className="job-facts">
            <h2 id={`${headingId}-parameters`} className="label">
              Parameters
            </h2>
            <ul className="job-param-list" aria-labelledby={`${headingId}-parameters`}>
              {run.parameters.map((p) => (
                <li key={p.name}>
                  <span className="tag fit">{p.name}</span>
                  <span className="mono">{shownValue(p.value)}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="meta muted small">
          job run {run.id} · queued {exactWhen(run.queued_at)}
          {run.completed_at && ` · ended ${exactWhen(run.completed_at)}`}
        </div>
      </div>

      {canceling && (
        <ConfirmDialog
          title="Cancel job run"
          body="The step it is on, and each step running beside it, is canceled and no later step starts. A pipeline's merge, or SQL, that has already started on the destination may still complete."
          confirmLabel="Cancel this run"
          busy={busy}
          error={cancelError}
          onConfirm={() => void confirmCancel()}
          onCancel={() => {
            setCanceling(false)
            setCancelError(null)
          }}
        />
      )}
    </div>
  )
}
