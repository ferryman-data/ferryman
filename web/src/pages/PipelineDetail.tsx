import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type CatalogOptions, type Connection, type Pipeline, type Run } from '../api/client'
import RunsTable from '../components/RunsTable'
import PipelineActions from '../components/PipelineActions'
import Pagination from '../components/Pagination'
import RunFilters from '../components/RunFilters'
import { DEFAULT_PAGE_SIZE } from '../lib/pagination'
import { pipelineStatusClass, statusLabel } from '../lib/runs'
import { loadFailed } from '../lib/errors'
import { useLatestRequest } from '../lib/latest'

export default function PipelineDetail() {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const [pipeline, setPipeline] = useState<Pipeline | null>(null)
  const [runs, setRuns] = useState<Run[] | null>(null)
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE)
  const [status, setStatus] = useState('')
  const [options, setOptions] = useState<CatalogOptions | null>(null)
  const [connections, setConnections] = useState<Connection[]>([])
  // One slot per request, so a request that succeeds clears only its own earlier failure.
  const [errors, setErrors] = useState<Record<string, string | null>>({})
  const setErrorFor = (key: string, message: string | null) =>
    setErrors((prev) => ({ ...prev, [key]: message }))
  const error = Object.values(errors).find((e) => e) ?? null
  const beginRequest = useLatestRequest()

  const loadPipeline = useCallback(() => {
    if (!id) return
    api
      .getPipeline(id)
      .then((p) => {
        setPipeline(p)
        setErrorFor('pipeline', null)
      })
      .catch((e) => setErrorFor('pipeline', loadFailed('this pipeline', e)))
  }, [id])

  const loadRuns = useCallback(() => {
    if (!id) return
    const isCurrent = beginRequest()
    api
      .pipelineRuns(id, {
        limit: pageSize,
        offset: (page - 1) * pageSize,
        status: status || undefined,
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
  }, [id, page, pageSize, status, beginRequest])

  // Separate effects: paging or filtering refetches only the runs.
  useEffect(loadPipeline, [loadPipeline])
  useEffect(loadRuns, [loadRuns])
  useEffect(() => {
    api
      .listConnections()
      .then(setConnections)
      .catch((e) => setErrorFor('connections', loadFailed('connections', e)))
    api
      .catalogOptions()
      .then(setOptions)
      .catch((e) => setErrorFor('options', loadFailed('filter options', e)))
  }, [])

  const refresh = () => {
    loadPipeline()
    loadRuns()
  }

  const names = useMemo(
    () => Object.fromEntries(connections.map((c) => [c.id, c.name])),
    [connections],
  )

  // Without the error branch a failed fetch left this spinning on "Loading…" forever.
  if (!pipeline) {
    return error ? (
      <div>
        <div className="page-head">
          <h2>
            <Link to="/pipelines" className="link">
              Pipelines
            </Link>
          </h2>
        </div>
        <p className="error">{error}</p>
      </div>
    ) : (
      <div className="muted">Loading…</div>
    )
  }

  const src = names[pipeline.source_connection_id] ?? pipeline.source_connection_id.slice(0, 8)
  const dst = names[pipeline.destination_connection_id] ?? pipeline.destination_connection_id.slice(0, 8)

  return (
    <div>
      <div className="page-head">
        <h2>
          <Link to="/pipelines" className="link">
            Pipelines
          </Link>{' '}
          <span className="muted">/</span> <span className="mono">{pipeline.name}</span>
        </h2>
        <div className="row-actions">
          <Link
            to={`/pipelines/${pipeline.id}/edit`}
            className="btn-icon"
            aria-label="Edit pipeline"
            title="Edit pipeline"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M4 20h4L18.5 9.5a2.1 2.1 0 0 0-3-3L5 17v3z" />
              <path d="M14.5 5.5 18.5 9.5" />
            </svg>
          </Link>
          <PipelineActions
            pipeline={pipeline}
            onChanged={refresh}
            onDeleted={() => navigate('/pipelines')}
          />
          <span className={pipelineStatusClass(pipeline.status)}>{statusLabel(pipeline.status)}</span>
        </div>
      </div>
      {error && <p className="error">{error}</p>}

      <div className="card detail-card">
        <div className="spec">
          <span className="node">{src}</span>
          <span className="tag">{pipeline.stream}</span>
          <span className="arrow">──▸</span>
          <span className="node">{dst}</span>
        </div>
        <div className="row">
          <span className="k">Read</span>
          <span className="tag">{pipeline.read_strategy}</span>
          <span className="k">Write</span>
          <span className="tag">{pipeline.write_mode}</span>
          <span className="k">Delete</span>
          <span className="tag">{pipeline.delete_strategy}</span>
          <span className="k">Schedule</span>
          <span className="tag">{pipeline.schedule_type}</span>
        </div>
        <div className="row">
          <span className="k">Primary key</span>
          {pipeline.primary_key_columns.map((c) => (
            <span key={c} className="tag accent">{c}</span>
          ))}
        </div>
      </div>

      <div className="label">Run history</div>
      <RunFilters
        statuses={options?.run_statuses ?? []}
        status={status}
        onStatus={(v) => {
          setStatus(v)
          setPage(1)
        }}
      />
      <RunsTable runs={runs} error={errors.runs ?? null} onCancelled={refresh} />
      <Pagination
        page={page}
        pageSize={pageSize}
        total={total}
        onPage={setPage}
        onPageSize={(n) => {
          setPageSize(n)
          setPage(1)
        }}
      />
    </div>
  )
}