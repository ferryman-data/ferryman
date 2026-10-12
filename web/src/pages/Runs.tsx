import { useEffect, useMemo, useState } from 'react'
import { api, type CatalogOptions, type Pipeline, type Run } from '../api/client'
import RunsTable from '../components/RunsTable'
import Pagination from '../components/Pagination'
import { DEFAULT_PAGE_SIZE } from '../lib/pagination'
import RunFilters from '../components/RunFilters'
import { loadFailed } from '../lib/errors'
import { useLatestRequest } from '../lib/latest'

export default function Runs() {
  const [runs, setRuns] = useState<Run[] | null>(null)
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE)
  const [pipelines, setPipelines] = useState<Pipeline[]>([])
  const [options, setOptions] = useState<CatalogOptions | null>(null)
  const [status, setStatus] = useState('')
  const [pipelineId, setPipelineId] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [refresh, setRefresh] = useState(0)
  const beginRequest = useLatestRequest()

  useEffect(() => {
    const isCurrent = beginRequest()
    api
      .listRuns({
        limit: pageSize,
        offset: (page - 1) * pageSize,
        status: status || undefined,
        pipeline_id: pipelineId || undefined,
      })
      .then((p) => {
        if (!isCurrent()) return
        setRuns(p.items)
        setTotal(p.total)
        setError(null)
      })
      .catch((e) => {
        if (isCurrent()) setError(loadFailed('runs', e))
      })
  }, [page, pageSize, status, pipelineId, refresh, beginRequest])

  useEffect(() => {
    api.listPipelines().then(setPipelines).catch((e) => setError(loadFailed('pipelines', e)))
    api.catalogOptions().then(setOptions).catch((e) => setError(loadFailed('filter options', e)))
  }, [])

  const names = useMemo(
    () => Object.fromEntries(pipelines.map((p) => [p.id, p.name])),
    [pipelines],
  )

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h2>Runs</h2>
          <span className="subtitle">Execution history across all pipelines. Click a run for its timeline and errors.</span>
        </div>
      </div>
      {error && <p className="error">{error}</p>}
      <RunFilters
        statuses={options?.run_statuses ?? []}
        status={status}
        onStatus={(v) => {
          setStatus(v)
          setPage(1)
        }}
        pipelines={pipelines}
        pipelineId={pipelineId}
        onPipeline={(v) => {
          setPipelineId(v)
          setPage(1)
        }}
      />
      <RunsTable
        runs={runs}
        error={error}
        pipelineName={(id) => names[id] ?? id.slice(0, 8)}
        onCancelled={() => setRefresh((n) => n + 1)}
        onClearFilters={
          status || pipelineId
            ? () => {
                setStatus('')
                setPipelineId('')
                setPage(1)
              }
            : undefined
        }
      />
      <Pagination
        page={page}
        pageSize={pageSize}
        total={total}
        onPage={setPage}
        onPageSize={(n) => {
          setPageSize(n)
          setPage(1) // otherwise a deep page can land past the end of the new paging
        }}
      />
    </div>
  )
}
