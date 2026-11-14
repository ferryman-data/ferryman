import { useCan } from '../auth/permissions'
import Breadcrumb from './Breadcrumb'
import RunsTable from './RunsTable'

// The pipeline page before its pipeline has answered, in the page's own shape: the header's
// buttons, the summary card's three groups and its totals, and the run history each hold their
// place, so nothing moves when the pipeline arrives. Bars only: every word here is one the
// loaded page shows in the same place.
export default function PipelineDetailSkeleton() {
  const can = useCan()
  // As many buttons as this viewer will get: edit and restart, run, pause and disable, delete.
  const buttons =
    (can('pipelines:update') ? 2 : 0) + (can('pipelines:operate') ? 3 : 0) + (can('pipelines:delete') ? 1 : 0)
  const bars = (n: number) => Array.from({ length: n }, (_, i) => i)
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb trail={[{ label: 'Pipelines', to: '/pipelines' }]} />
          <span className="subtitle">
            <span className="visually-hidden">Loading…</span>
            <span className="skeleton sk-word" />
          </span>
        </div>
        <div className="row-actions">
          {bars(buttons).map((i) => (
            <span key={i} className="skeleton sk-button" />
          ))}
        </div>
      </div>
      <div className="card detail-card">
        <span className="skeleton sk-route" />
        <div className="detail-groups">
          {bars(3).map((g) => (
            <section key={g}>
              <span className="skeleton sk-word" />
              {bars(4).map((i) => (
                <div key={i} className="sk-pair">
                  <span className="skeleton" />
                  <span className="skeleton" />
                </div>
              ))}
            </section>
          ))}
        </div>
        <div className="sk-totals">
          {bars(4).map((i) => (
            <div key={i}>
              <span className="skeleton sk-word" />
              <span className="skeleton sk-figure" />
              <span className="skeleton" />
            </div>
          ))}
        </div>
      </div>
      <h2 className="label">Run history</h2>
      <RunsTable runs={null} />
    </div>
  )
}
