import { useCallback, useEffect, useId, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type Job, type JobRun } from '../api/client'
import { useCanOn } from '../auth/permissions'
import { EditIcon } from '../components/ActionIcons'
import Breadcrumb from '../components/Breadcrumb'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import Figure from '../components/Figure'
import JobActions from '../components/JobActions'
import JobFlow from '../components/JobFlow'
import JobPageSkeleton, { FlowSkeleton } from '../components/JobPageSkeleton'
import Notice from '../components/Notice'
import PageState from '../components/PageState'
import Pagination from '../components/Pagination'
import RefreshButton from '../components/RefreshButton'
import Segmented from '../components/Segmented'
import { SkeletonRows } from '../components/Skeleton'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import {
  besideText,
  STEP_KIND_TAG,
  firstRunStep,
  heldSteps,
  jobRunActive,
  jobRunStatus,
  parameterTypeName,
  progressText,
  recentText,
  shownValue,
  stoppedSteps,
  usualDuration,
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
  statusLabel,
} from '../lib/runs'
import { nextRunText, retryText, scheduleText } from '../lib/schedule'
import { useNow } from '../lib/useNow'
import { usePolling } from '../lib/usePolling'
import TableScroll from '../components/TableScroll'

// Keyed on the id, so moving between jobs never shows the previous one's runs.
// How often "in 3 minutes" is worked out again, as on a pipeline's page.
const CLOCK_MS = 15000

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
  // As on Data flow: the diagram unless the address asks for the other view.
  const view = url.get('view') === 'steps' ? 'steps' : 'diagram'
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
  const now = useNow(CLOCK_MS)
  const due = job?.next_run_at != null && new Date(job.next_run_at).getTime() <= now.getTime()
  // A run that is due is looked for too, as on a pipeline's page: the scheduler starts it on its
  // next tick.
  usePolling(
    refresh,
    (runs ?? []).some(jobRunActive) || Boolean(job?.last_run && jobRunActive(job.last_run)) || due,
  )

  if (!job)
    return errors.job ? (
      <PageState section={{ label: 'Jobs', to: '/jobs' }} error={errors.job} />
    ) : (
      // Pause and delete as icons, Edit and Run now by name, for whoever may: a restricted job's
      // are fewer, once it is known.
      <JobPageSkeleton
        buttons={(canOn('jobs:operate') ? 1 : 0) + (canOn('jobs:delete') ? 1 : 0)}
        named={(canOn('jobs:update') ? 1 : 0) + (canOn('jobs:operate') ? 1 : 0)}
        figures={5}
      >
        <div className="card job-card">
          <div className="job-view">
            <h2 className="label">{view === 'steps' ? 'Steps' : 'Flow'}</h2>
            <span className="skeleton sk-switch" />
          </div>
          <FlowSkeleton />
        </div>
        <div className="list-card">
          <div className="table-filters">
            <div className="list-lead">
              <h2 className="card-title">Runs</h2>
            </div>
          </div>
          <JobRunsTable runs={null} error={null} refreshing={false} />
        </div>
      </JobPageSkeleton>
    )

  const parameters = job.parameters ?? []
  const stopped = stoppedSteps(job)
  const held = heldSteps(job)
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb trail={[{ label: 'Jobs', to: '/jobs' }, { label: job.name }]} />
          <span className="subtitle">
            <span className={pipelineStatusClass(job.status)}>{statusLabel(job.status)}</span>
            {job.status === 'ACTIVE' && job.held_by && (
              <>
                <span className={pipelineStatusClass(job.held_by.state)}>
                  {statusLabel(job.held_by.state)}
                </span>
                <span className="muted small">by {job.held_by.connection_name}</span>
              </>
            )}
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
        <Notice tone="warn" title="A step's pipeline is disabled">
          {stopped.join(', ')}: a run of this job fails when it reaches a pipeline that is disabled.
        </Notice>
      )}
      {held.length > 0 && (
        <Notice tone="warn" title="A step's pipeline is paused">
          {held.join(', ')}: a run of this job waits there until the pipeline is resumed. Steps beside it
          still run, and no later step starts until it has finished.
        </Notice>
      )}

      <JobFigures job={job} now={now} />

      <div className="card job-card">
        {job.description && <p className="muted">{job.description}</p>}
        {/* One part, two views of the same steps: the heading says which is shown. */}
        <div className="job-view">
          <h2 id={`${groupId}-steps`} className="label">
            {view === 'steps' ? 'Steps' : 'Flow'}
          </h2>
          <div className="pager-filter">
            <Segmented
              name="job-view"
              ariaLabel="View"
              value={view}
              options={[
                { value: 'diagram', label: 'Diagram' },
                { value: 'steps', label: 'Steps' },
              ]}
              onChange={(v) => url.set({ view: v === 'steps' ? 'steps' : null })}
            />
          </div>
        </div>
        {view === 'diagram' ? (
          <JobFlow steps={job.steps} label="The job's steps, in the order they run" />
        ) : (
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
                        <span className={STEP_KIND_TAG.PIPELINE}>Pipeline</span>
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
                        <span className={STEP_KIND_TAG.SQL}>SQL</span>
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
        )}
        {/* Its parameters, a line along the card's foot: nothing at all for a job with none. */}
        {parameters.length > 0 && (
          <div className="job-facts">
            <h2 id={`${groupId}-parameters`} className="label">
              Parameters
            </h2>
            <ul className="job-param-list" aria-labelledby={`${groupId}-parameters`}>
              {parameters.map((p) => (
                <li key={p.name}>
                  <span className="tag fit">{p.name}</span>
                  <span className="muted small">
                    {parameterTypeName(p.type)}, default <span className="mono">{shownValue(p.default)}</span>
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>

      <div className="list-card">
        <div className="table-filters">
          <div className="list-lead">
            <h2 className="card-title">Runs</h2>
            <RefreshButton what="runs" onRefresh={refresh} />
          </div>
        </div>
        <JobRunsTable
          runs={runs}
          error={errors.runs ?? null}
          refreshing={runs !== null && answered !== asking}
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

// What the job's page says before its lists: how its last run went and when the next one is, how
// long a run usually takes, and how its latest runs ended, all from the server's answer.
function JobFigures({ job, now }: { job: Job; now: Date }) {
  const last = job.last_run
  const recent = job.recent_runs ?? []
  const usual = usualDuration(recent)
  const shown = last ? jobRunStatus(last) : null
  return (
    <div className="card job-figures">
      <div className="figure-strip">
        <Figure
          name="Last run"
          note={
            last ? (
              <Link to={`/jobs/${job.id}/runs/${last.id}`} className="link">
                {last.waiting_since && jobRunActive(last)
                  ? `waiting since ${shortWhen(last.waiting_since)}`
                  : `started ${relativeTime(last.queued_at)}`}
              </Link>
            ) : undefined
          }
        >
          {last && shown ? <span className={shown.className}>{shown.label}</span> : 'Never run'}
        </Figure>
        <Figure name="Schedule">{scheduleText(job.schedule_type, job.schedule_config, true)}</Figure>
        <Figure name="Next run" note={job.next_run_at ? exactWhen(job.next_run_at) : undefined}>
          {job.next_run_at
            ? nextRunText({ at: job.next_run_at, attempt: 1, kind: 'scheduled' }, now)
            : job.held_by && job.status === 'ACTIVE' && job.schedule_type !== 'MANUAL'
              ? `When ${job.held_by.connection_name} is ${job.held_by.state === 'DISABLED' ? 'enabled' : 'resumed'}`
              : last && jobRunActive(last)
                ? 'After this run'
                : job.status === 'PAUSED'
                  ? 'Schedule paused'
                  : job.schedule_type === 'MANUAL'
                    ? 'When run by hand'
                    : 'Not scheduled'}
        </Figure>
        <Figure
          name="Usually takes"
          note={usual === null ? undefined : 'the middle of its latest successful runs'}
        >
          {usual === null
            ? 'No successful run yet'
            : formatBetween(new Date(0).toISOString(), new Date(usual).toISOString())}
        </Figure>
        <Figure
          name="Latest runs"
          note={job.failing_since ? `failing since ${shortWhen(job.failing_since)}` : undefined}
        >
          {recentText(recent) ?? 'None has ended yet'}
        </Figure>
      </div>
    </div>
  )
}

function JobRunsTable({
  runs,
  error,
  refreshing,
}: {
  runs: JobRun[] | null
  error: string | null
  refreshing: boolean
}) {
  const navigate = useNavigate()
  return (
    <TableScroll>
      <table className="grid" aria-busy={refreshing || undefined}>
        <thead>
          <tr>
            <th>Started</th>
            <th>Status</th>
            <th className="grow">Result</th>
            <th className="opt-col card-hide">Duration</th>
          </tr>
        </thead>
        <tbody>
          {(runs ?? []).map((r) => {
            const shown = jobRunStatus(r)
            const to = `/jobs/${r.job_id}/runs/${r.id}`
            return (
              <tr
                key={r.id}
                className="clickable"
                onClick={(e) => {
                  // A click on the link navigates by itself; the row must not push it again.
                  if (!(e.target as HTMLElement).closest('a')) navigate(to)
                }}
              >
                <td className="when">
                  <Link to={to} className="link">
                    {shortWhen(r.queued_at)}
                  </Link>
                  {r.scheduled_for === null && <span className="muted small when-note">run by hand</span>}
                </td>
                <td data-label="Status">
                  <span className={shown.className}>{shown.label}</span>
                </td>
                <td className="grow reason" data-label="Result">
                  {progressText(r) ??
                    r.error_message ??
                    `${r.steps.filter((s) => s.status === 'SUCCEEDED').length} of ${r.steps.length} ${r.steps.length === 1 ? 'step' : 'steps'} succeeded`}
                  {(r.retry_of || firstRunStep(r) > 1) && (
                    <span className="muted small when-note">
                      {r.retry_of ? 'a retry, ' : ''}from step {firstRunStep(r)}
                    </span>
                  )}
                </td>
                <td className="opt-col card-hide">
                  {formatBetween(r.queued_at, r.completed_at ?? new Date().toISOString())}
                </td>
              </tr>
            )
          })}
          {listStatus(runs, error) === 'loading' && <SkeletonRows />}
          {listStatus(runs, error) === 'empty' && (
            <EmptyRow colSpan={4} title="No runs yet">
              Run it now, or wait for its schedule.
            </EmptyRow>
          )}
        </tbody>
      </table>
    </TableScroll>
  )
}
