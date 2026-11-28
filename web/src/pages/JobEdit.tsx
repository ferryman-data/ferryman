import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, type Job } from '../api/client'
import Breadcrumb from '../components/Breadcrumb'
import FormSkeleton from '../components/FormSkeleton'
import JobForm from '../components/JobForm'
import PageState from '../components/PageState'
import { loadFailed } from '../lib/errors'

// Keyed on the id, so moving between jobs never shows the previous one's fields.
export default function JobEdit() {
  const { id } = useParams<{ id: string }>()
  return <JobEditPage key={id} id={id} />
}

function JobEditPage({ id }: { id: string | undefined }) {
  const navigate = useNavigate()
  const [job, setJob] = useState<Job | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (id)
      api
        .getJob(id)
        .then(setJob)
        .catch((e) => setError(loadFailed('this job', e)))
  }, [id])

  if (error || !job)
    return (
      <PageState
        section={{ label: 'Jobs', to: '/jobs' }}
        error={error}
        loading={<FormSkeleton className="card form wizard full" fields={6} label="Loading the job…" />}
      />
    )

  const back = () => navigate(`/jobs/${job.id}`)
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb
            trail={[
              { label: 'Jobs', to: '/jobs' },
              { label: job.name, to: `/jobs/${job.id}` },
              { label: 'Edit' },
            ]}
          />
        </div>
      </div>
      <JobForm existing={job} onSaved={back} onCancel={back} />
    </div>
  )
}
