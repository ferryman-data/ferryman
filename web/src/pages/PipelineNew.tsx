import { useNavigate, useSearchParams } from 'react-router-dom'
import ManyWizard from '../wizard/ManyWizard'
import TablesSwitch from '../wizard/TablesSwitch'
import Wizard from '../wizard/Wizard'
import Breadcrumb from '../components/Breadcrumb'

export default function PipelineNew() {
  const navigate = useNavigate()
  // One table, or a pipeline for each of several (wizard/TablesSwitch): two flows with no state
  // in common, so each is mounted afresh.
  const many = useSearchParams()[0].get('tables') === 'many'
  const done = () => navigate('/pipelines')
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb trail={[{ label: 'Pipelines', to: '/pipelines' }, { label: 'New pipeline' }]} />
        </div>
      </div>
      {/* Outside both wizards: inside one it would be replaced with it on a change, and the
          focus on it lost. */}
      <div className="wizard-kind">
        <TablesSwitch />
      </div>
      {many ? (
        <ManyWizard key="many" onDone={done} onCancel={done} />
      ) : (
        <Wizard key="one" onDone={done} onCancel={done} />
      )}
    </div>
  )
}
