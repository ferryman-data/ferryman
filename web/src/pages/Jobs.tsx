import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, type Job } from '../api/client'
import { useCan } from '../auth/permissions'
import { PlusIcon } from '../components/ActionIcons'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import JobActions from '../components/JobActions'
import ListFoot from '../components/ListFoot'
import RefreshButton from '../components/RefreshButton'
import { SkeletonRows } from '../components/Skeleton'
import { FullText } from '../components/Tooltip'
import { loadFailed } from '../lib/errors'
import { jobRunActive, jobRunStatus, stepsText } from '../lib/jobs'
import { useLatestRequest } from '../lib/latest'
import { listStatus } from '../lib/listState'
import { pipelineStatusClass, relativeTime, shortWhen, statusLabel } from '../lib/runs'
import { nextRunText, scheduleText } from '../lib/schedule'
import { usePolling } from '../lib/usePolling'
import TableScroll from '../components/TableScroll'

export default function Jobs() {
  const can = useCan()
  const navigate = useNavigate()
  const [jobs, setJobs] = useState<Job[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  const beginRequest = useLatestRequest()

  // Latest wins: polling overlaps with the reload an action triggers.
  const load = useCallback(() => {
    const isCurrent = beginRequest()
    return api
      .listJobs()
      .then((j) => {
        if (!isCurrent()) return
        setJobs(j)
        setError(null)
      })
      .catch((e) => {
        if (isCurrent()) setError(loadFailed('jobs', e))
      })
  }, [beginRequest])
  useEffect(() => {
    void load()
  }, [load])
  // Follow a run in flight without a reload; stops once none is.
  usePolling(
    () => void load(),
    (jobs ?? []).some((j) => j.last_run && jobRunActive(j.last_run)),
  )

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Jobs</h1>
          <span className="subtitle">
            Pipelines and SQL run in a set order. Each step starts when the one before it has succeeded.
          </span>
        </div>
      </div>
      {error && <ErrorText>{error}</ErrorText>}

      <div className="list-card">
        <div className="table-filters">
          <div className="list-lead">
            <RefreshButton what="jobs" onRefresh={load} />
          </div>
          <div className="list-actions">
            {can('jobs:create') && (
              <Link to="/jobs/new" className="btn">
                <PlusIcon />
                New job
              </Link>
            )}
          </div>
        </div>
        <TableScroll>
          <table className="grid">
            <thead>
              <tr>
                <th>Name</th>
                <th className="grow">Steps</th>
                <th className="opt-col">Schedule</th>
                <th>Last run</th>
                <th className="opt-col">Next run</th>
                <th className="actions-cell" />
              </tr>
            </thead>
            <tbody>
              {(jobs ?? []).map((j) => (
                <tr
                  key={j.id}
                  className="clickable"
                  onClick={(e) => {
                    // A click on the name link navigates by itself; the row must not push it again.
                    if (!(e.target as HTMLElement).closest('a')) navigate(`/jobs/${j.id}`)
                  }}
                >
                  <td>
                    <span className="name-cell">
                      <FullText text={j.name}>
                        <Link to={`/jobs/${j.id}`} className="link cap">
                          {j.name}
                        </Link>
                      </FullText>
                      {j.usable === false && <span className="tag word restricted-tag">Restricted</span>}
                      {j.status !== 'ACTIVE' ? (
                        <span className={pipelineStatusClass(j.status)}>{statusLabel(j.status)}</span>
                      ) : (
                        // Active itself, and held: a connection a step acts through is paused or
                        // disabled, as a pipeline's (#484).
                        j.held_by && (
                          <>
                            <span className={pipelineStatusClass(j.held_by.state)}>
                              {statusLabel(j.held_by.state)}
                            </span>
                            <span className="muted small">by {j.held_by.connection_name}</span>
                          </>
                        )
                      )}
                    </span>
                  </td>
                  <FullText text={stepsText(j.steps)}>
                    <td className="grow muted card-full" data-label="Steps">
                      {j.steps.length}: {stepsText(j.steps)}
                    </td>
                  </FullText>
                  <td className="opt-col" data-label="Schedule">
                    {scheduleText(j.schedule_type, j.schedule_config)}
                  </td>
                  <td className="last-run" data-label="Last run">
                    {j.last_run ? (
                      <span className="run-at">
                        <span className={jobRunStatus(j.last_run).className}>
                          {jobRunStatus(j.last_run).label}
                        </span>
                        <Link to={`/jobs/${j.id}/runs/${j.last_run.id}`} className="link small">
                          {relativeTime(j.last_run.queued_at)}
                        </Link>
                        {j.failing_since && (
                          <span className="muted small">failing since {shortWhen(j.failing_since)}</span>
                        )}
                      </span>
                    ) : (
                      <span className="muted">Never</span>
                    )}
                  </td>
                  <td className="opt-col muted" data-label="Next run">
                    {j.next_run_at
                      ? nextRunText({ at: j.next_run_at, attempt: 1, kind: 'scheduled' }, new Date())
                      : '—'}
                  </td>
                  <td className="actions-cell" onClick={(e) => e.stopPropagation()}>
                    <JobActions job={j} onChanged={() => void load()} />
                  </td>
                </tr>
              ))}
              {listStatus(jobs, error) === 'loading' && <SkeletonRows />}
              {listStatus(jobs, error) === 'empty' && (
                <EmptyRow colSpan={6} title="No jobs yet">
                  A job runs pipelines one after another, and SQL on a destination once they have loaded.
                </EmptyRow>
              )}
            </tbody>
          </table>
        </TableScroll>
        <ListFoot shown={jobs?.length ?? 0} total={jobs?.length ?? null} noun={['job', 'jobs']} />
      </div>
      {/* Said once under the table, as on Pipelines: a tag can't take focus. */}
      {(jobs ?? []).some((j) => j.usable === false) && (
        <p className="muted small">
          Restricted: a connection one of its steps uses is for teams you are not in, so you can see the job
          but not change or run it.
        </p>
      )}
    </div>
  )
}
