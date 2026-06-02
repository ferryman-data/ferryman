import { useEffect, useMemo, useState } from 'react'
import { api, type Pipeline, type Run } from '../api/client'
import RunsTable from '../components/RunsTable'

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

  return (
    <div>
      <div className="page-head">
        <h2>Overview</h2>
      </div>
      <div className="tiles">
        <div className="tile">
          <div className="big ok">{succeeded}</div>
          succeeded (recent)
        </div>
        <div className="tile">
          <div className="big fail">{failed}</div>
          failed (recent)
        </div>
        <div className="tile">
          <div className="big">{pipelines.length}</div>
          pipelines
        </div>
      </div>
      <div className="label">Recent runs</div>
      <RunsTable runs={runs.slice(0, 15)} pipelineName={(id) => names[id] ?? id.slice(0, 8)} />
    </div>
  )
}
