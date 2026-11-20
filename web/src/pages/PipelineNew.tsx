import { useNavigate } from 'react-router-dom'
import Wizard from '../wizard/Wizard'
import Breadcrumb from '../components/Breadcrumb'

export default function PipelineNew() {
  const navigate = useNavigate()
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb trail={[{ label: 'Pipelines', to: '/pipelines' }, { label: 'New pipeline' }]} />
        </div>
      </div>
      <Wizard onDone={() => navigate('/pipelines')} onCancel={() => navigate('/pipelines')} />
    </div>
  )
}
