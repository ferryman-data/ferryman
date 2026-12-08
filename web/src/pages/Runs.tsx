import { useCallback, useEffect, useState } from 'react'
import { useCan } from '../auth/permissions'
import { Link } from 'react-router-dom'
import { api, type Pipeline, type Run } from '../api/client'
import RunsTable from '../components/RunsTable'
import Pagination from '../components/Pagination'
import { useListParams } from '../lib/listParams'
import RunFilters from '../components/RunFilters'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { useLatestRequest } from '../lib/latest'
import { filterStatuses, isActive, runFloor } from '../lib/runs'
import { usePolling } from '../lib/usePolling'
import ErrorText from '../components/ErrorText'

export default function Runs() {
  const can = useCan()
  // The pipeline filter lists pipelines, which runs:view doesn't imply (#138); each run names its
  // own pipeline.
  const canPipelines = can('pipelines:view')
  const [runs, setRuns] = useState<Run[] | null>(null)
  const [total, setTotal] = useState(0)
  // Which page and filters the rows on screen answer: until they answer what is asked now, the
  // table keeps them and says it is being read again. A poll asks the same thing, and says nothing.
  const [answered, setAnswered] = useState('')
  const url = useListParams()
  const { page, pageSize } = url
  const status = url.get('status')
  const pipelineId = url.get('pipeline')
  // The runs that were steps of one job run: where a job run's step links to (JobRunSteps).
  const jobRunId = url.get('job_run')
  // Only runs that extracted at least so many rows, and that took at least so many seconds.
  const minRows = url.get('min_rows')
  const minSeconds = url.get('min_seconds')
  const [pipelines, setPipelines] = useState<Pipeline[]>([])
  const [error, setErrorFor, errors] = useErrorSlots()
  const beginRequest = useLatestRequest()

  const asking = [page, pageSize, status, pipelineId, jobRunId, minRows, minSeconds].join('|')
  const load = useCallback(() => {
    const isCurrent = beginRequest()
    return api
      .listRuns({
        limit: pageSize,
        offset: (page - 1) * pageSize,
        status: filterStatuses(status),
        pipeline_id: pipelineId || undefined,
        job_run_id: jobRunId || undefined,
        minRows: runFloor(minRows),
        minSeconds: runFloor(minSeconds),
      })
      .then((p) => {
        if (!isCurrent()) return
        setRuns(p.items)
        setTotal(p.total)
        setErrorFor('runs', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('runs', loadFailed('runs', e))
      })
      .finally(() => {
        if (isCurrent()) setAnswered(asking)
      })
  }, [page, pageSize, status, pipelineId, jobRunId, minRows, minSeconds, asking, beginRequest, setErrorFor])
  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    if (canPipelines)
      api
        .listPipelines()
        .then(setPipelines)
        .catch((e) => setErrorFor('pipelines', loadFailed('pipelines', e)))
  }, [canPipelines, setErrorFor])

  // Follow a queued or running run without a reload; stops once none is in flight.
  usePolling(
    load,
    (runs ?? []).some((r) => isActive(r.status)),
  )

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Runs</h1>
          <span className="subtitle">
            Execution history across all pipelines. Click a run for its timeline and errors.
          </span>
        </div>
      </div>
      {error && <ErrorText>{error}</ErrorText>}
      <div className="list-card">
        <RunFilters
          status={status}
          onStatus={(v) => url.set({ status: v, page: null })}
          pipelines={canPipelines ? pipelines : undefined}
          pipelineId={pipelineId}
          onPipeline={(v) => url.set({ pipeline: v, page: null })}
          minRows={minRows}
          onMinRows={(v) => url.set({ min_rows: v, page: null })}
          minSeconds={minSeconds}
          onMinSeconds={(v) => url.set({ min_seconds: v, page: null })}
          onRefresh={load}
        />
        {jobRunId && (
          <p className="list-help">
            Only the runs that were steps of one job run.{' '}
            <Link to="/runs" className="link">
              Show every run
            </Link>
          </p>
        )}
        <RunsTable
          runs={runs}
          refreshing={runs !== null && answered !== asking}
          // Its own request's failure only: with the filter's pipelines failed, the table was
          // headers with no "Loading…" until its runs answered.
          error={errors.runs ?? null}
          showPipeline
          onCanceled={can('pipelines:operate') ? () => void load() : undefined}
          onClearFilters={
            status || pipelineId || jobRunId || minRows || minSeconds
              ? () =>
                  url.set({
                    status: null,
                    pipeline: null,
                    job_run: null,
                    min_rows: null,
                    min_seconds: null,
                    page: null,
                  })
              : undefined
          }
        />
        <Pagination
          page={page}
          pageSize={pageSize}
          total={total}
          busy={runs !== null && answered !== asking}
          onPage={(n) => url.set({ page: n })}
          // Back to the first page: a deep page can land past the end of the new paging.
          onPageSize={(n) => url.set({ size: n, page: null })}
        />
      </div>
    </div>
  )
}
