import { useSearchParams } from 'react-router-dom'
import Segmented from '../components/Segmented'

// Above the wizard's card, since it decides which wizard that is: a pipeline for one table, or
// one for each of several (`?tables=many`). The two share no state, so a change starts the other
// from its own draft, at its first step. The page renders it, never a wizard: it has to outlive
// the one it replaces.
export default function TablesSwitch() {
  const [params, setParams] = useSearchParams()
  const value = params.get('tables') === 'many' ? 'many' : 'one'
  return (
    <Segmented
      name="tables"
      ariaLabel="Tables"
      value={value}
      options={[
        { value: 'one', label: 'One table' },
        { value: 'many', label: 'Several tables' },
      ]}
      onChange={(v) => setParams(v === 'many' ? { tables: 'many' } : {})}
    />
  )
}
