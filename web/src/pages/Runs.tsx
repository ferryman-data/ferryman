import { useEffect, useMemo, useState } from 'react'
import { api, type Pipeline, type Run } from '../api/client'
import RunsTable from '../components/RunsTable'

export default function Runs() {
  const [runs, setRuns] = useState<Run[]>([])
  const [pipelines, setPipelines] = useState<Pipeline[]>([])

  useEffect(() => {
    api.listRuns({ limit: 100 }).then(setRuns).catch(() => undefined)
    api.listPipelines().then(setPipelines).catch(() => undefined)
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
          <span className="subtitle">Execution history across all pipelines. Click a failed run for details.</span>
        </div>
      </div>
      <RunsTable runs={runs} pipelineName={(id) => names[id] ?? id.slice(0, 8)} />
    </div>
  )
}
