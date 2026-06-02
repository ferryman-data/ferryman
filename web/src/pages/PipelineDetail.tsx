import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, type Pipeline, type Run } from '../api/client'
import RunsTable from '../components/RunsTable'

export default function PipelineDetail() {
  const { id } = useParams<{ id: string }>()
  const [pipeline, setPipeline] = useState<Pipeline | null>(null)
  const [runs, setRuns] = useState<Run[]>([])

  useEffect(() => {
    if (!id) return
    api.getPipeline(id).then(setPipeline).catch(() => undefined)
    api.pipelineRuns(id).then(setRuns).catch(() => undefined)
  }, [id])

  if (!pipeline) return <div className="muted">Loading…</div>

  return (
    <div>
      <div className="page-head">
        <h2>
          <Link to="/pipelines" className="link">
            Pipelines
          </Link>{' '}
          / <span className="mono">{pipeline.name}</span>
        </h2>
      </div>
      <div className="card small">
        <span className="mono">{pipeline.stream}</span> · {pipeline.read_strategy} ·{' '}
        {pipeline.write_mode} · delete {pipeline.delete_strategy} · PK (
        {pipeline.primary_key_columns.join(', ')}) · {pipeline.schedule_type} · {pipeline.status}
      </div>
      <div className="label">Runs</div>
      <RunsTable runs={runs} />
    </div>
  )
}
