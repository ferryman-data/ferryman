import { useNavigate } from 'react-router-dom'
import Wizard from '../wizard/Wizard'

export default function PipelineNew() {
  const navigate = useNavigate()
  return (
    <div>
      <div className="page-head">
        <h2>New pipeline</h2>
      </div>
      <Wizard onDone={() => navigate('/pipelines')} onCancel={() => navigate('/pipelines')} />
    </div>
  )
}
