import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type Pipeline } from '../api/client'
import PipelineEditForm from '../components/PipelineEditForm'
import { loadFailed } from '../lib/errors'

export default function PipelineEdit() {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const [pipeline, setPipeline] = useState<Pipeline | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (id) api.getPipeline(id).then(setPipeline).catch((e) => setError(loadFailed('this pipeline', e)))
  }, [id])

  if (error) return <p className="error">{error}</p>
  if (!pipeline) return <div className="muted">Loading…</div>

  const back = () => navigate(`/pipelines/${pipeline.id}`)

  return (
    <div>
      <div className="page-head">
        <h2>
          <Link to={`/pipelines/${pipeline.id}`} className="link">
            {pipeline.name}
          </Link>{' '}
          <span className="muted">/</span> Edit
        </h2>
      </div>
      <PipelineEditForm pipeline={pipeline} onSaved={back} onCancel={back} />
    </div>
  )
}
