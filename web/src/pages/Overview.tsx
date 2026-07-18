import { useEffect, useMemo, useState } from 'react'
import { api, type Pipeline, type Run } from '../api/client'
import RunsTable from '../components/RunsTable'

const fmt = (n: number) => n.toLocaleString()

export default function Overview() {
  const [runs, setRuns] = useState<Run[]>([])
  const [pipelines, setPipelines] = useState<Pipeline[]>([])

  useEffect(() => {
    api.listRuns({ limit: 50 }).then(setRuns).catch(() => undefined)
    api.listPipelines().then(setPipelines).catch(() => undefined)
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
        <h2>Overview</h2>
        <span className="muted small mono">last {runs.length} runs</span>
      </div>

      <div className="stat-hero">
        <div className="stat-big">
          <div className="k">Records extracted</div>
          <div className="n">{fmt(extracted)}</div>
          <div className="sub">pulled from sources across recent runs</div>
        </div>
        <div className="stat-big">
          <div className="k">Records written</div>
          <div className="n">{fmt(written)}</div>
          <div className="sub">merged into destinations across recent runs</div>
        </div>
      </div>

      <div className="stat-row">
        <div className="stat">
          <div className="n">{pipelines.length}</div>
          <div className="k">Pipelines</div>
        </div>
        <div className="stat">
          <div className="n ok">{succeeded}</div>
          <div className="k">Succeeded · recent</div>
        </div>
        <div className="stat">
          <div className={failed ? 'n fail' : 'n'}>{failed}</div>
          <div className="k">Failed · recent</div>
        </div>
      </div>

      <div className="label">Recent runs{active > 0 ? ` · ${active} in flight` : ''}</div>
      <RunsTable runs={runs.slice(0, 15)} pipelineName={(id) => names[id] ?? id.slice(0, 8)} />
    </div>
  )
}