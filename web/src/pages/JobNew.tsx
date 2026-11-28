import { useNavigate } from 'react-router-dom'
import Breadcrumb from '../components/Breadcrumb'
import JobForm from '../components/JobForm'

export default function JobNew() {
  const navigate = useNavigate()
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb trail={[{ label: 'Jobs', to: '/jobs' }, { label: 'New job' }]} />
        </div>
      </div>
      <JobForm onSaved={(job) => navigate(`/jobs/${job.id}`)} onCancel={() => navigate('/jobs')} />
    </div>
  )
}
