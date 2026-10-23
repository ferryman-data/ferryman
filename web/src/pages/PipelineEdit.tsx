import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, type Pipeline } from '../api/client'
import PipelineEditForm from '../components/PipelineEditForm'
import Breadcrumb from '../components/Breadcrumb'
import { loadFailed } from '../lib/errors'

// Keyed on the id: a reused instance kept the previous pipeline (and its error) on screen.
export default function PipelineEdit() {
  const { id } = useParams<{ id: string }>()
  return <PipelineEditPage key={id} id={id} />
}

function PipelineEditPage({ id }: { id: string | undefined }) {
  const navigate = useNavigate()
  const [pipeline, setPipeline] = useState<Pipeline | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (id)
      api
        .getPipeline(id)
        .then(setPipeline)
        .catch((e) => setError(loadFailed('this pipeline', e)))
  }, [id])

  if (error) return <p className="error">{error}</p>
  if (!pipeline) return <div className="muted">Loading…</div>

  const back = () => navigate(`/pipelines/${pipeline.id}`)

  return (
    <div>
      <div className="page-head">
        <Breadcrumb
          trail={[
            { label: 'Pipelines', to: '/pipelines' },
            { label: pipeline.name, to: `/pipelines/${pipeline.id}` },
            { label: 'Edit' },
          ]}
        />
      </div>
      <PipelineEditForm pipeline={pipeline} onSaved={back} onCancel={back} />
    </div>
  )
}
