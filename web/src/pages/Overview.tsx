import { useEffect, useMemo, useState } from 'react'
import { api, type Pipeline, type Run } from '../api/client'
import RunsTable from '../components/RunsTable'
import { loadFailed } from '../lib/errors'

const fmt = (n: number) => n.toLocaleString()

export default function Overview() {
  const [fetchedRuns, setRuns] = useState<Run[] | null>(null)
  const runs = fetchedRuns ?? []
  const [pipelines, setPipelines] = useState<Pipeline[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .listRuns({ limit: 50 })
      .then((p) => setRuns(p.items))
      .catch((e) => setError(loadFailed('runs', e)))
    api.listPipelines().then(setPipelines).catch((e) => setError(loadFailed('pipelines', e)))
  }, [])

  const names = useMemo(
    () => Object.fromEntries(pipelines.map((p) => [p.id, p.name])),
    [pipelines],
  )
  const succeeded = runs.filter((r) => r.status === 'SUCCEEDED').length
  const failed = runs.filter((r) => r.status === 'FAILED' || r.status === 'CONFIG_ERROR').length
  const active = runs.filter((r) => ['QUEUED', 'CLAIMED', 'RUNNING', 'STAGED', 'MERGING'].includes(r.status))
    .length
  const extracted = runs.reduce((s, r) => s + (r.records_extracted || 0), 0)
  const written = runs.reduce((s, r) => s + (r.records_written || 0), 0)

  return (
    <div>
      <div className="page-head">
        <h1>Overview</h1>
        <span className="muted small mono">last {runs.length} runs</span>
      </div>
      {error && <p className="error">{error}</p>}

      <div className="metric-strip">
        <div className="cell">
          <div className="k">Records extracted</div>
          <div className="n">{fmt(extracted)}</div>
          <div className="sub">pulled from sources</div>
        </div>
        <div className="cell">
          <div className="k">Records written</div>
          <div className="n">{fmt(written)}</div>
          <div className="sub">merged into destinations</div>
        </div>
        <div className="cell">
          <div className="k">Pipelines</div>
          <div className="n">{pipelines.length}</div>
          <div className="sub">configured</div>
        </div>
        <div className="cell">
          <div className="k">Succeeded</div>
          <div className="n ok">{succeeded}</div>
          <div className="sub">recent</div>
        </div>
        <div className="cell">
          <div className="k">Failed</div>
          <div className={failed ? 'n fail' : 'n'}>{failed}</div>
          <div className="sub">recent</div>
        </div>
      </div>

      <div className="label">Recent runs{active > 0 ? ` · ${active} in flight` : ''}</div>
      <RunsTable runs={fetchedRuns && fetchedRuns.slice(0, 15)} error={error} pipelineName={(id) => names[id] ?? id.slice(0, 8)} />
    </div>
  )
}