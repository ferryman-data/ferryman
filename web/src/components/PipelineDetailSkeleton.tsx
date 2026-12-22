import { useSearchParams } from 'react-router-dom'
import { useCan } from '../auth/permissions'
import Breadcrumb from './Breadcrumb'
import RunsTable from './RunsTable'

// One chart's card before its values have answered (or while the charts' code loads): its title,
// legend and plot at the loaded card's size. Each bar sits in a line as tall as the one it stands
// for (the title's 20px, the legend's 16px), so the card is the loaded card's height. `label` says
// in words what is loading, for a card that stands alone; a group of them says it once itself.
export function ChartCardSkeleton({ label }: { label?: string }) {
  return (
    <section className="card chart-card">
      {label && <span className="visually-hidden">{label}</span>}
      <div className="chart-head">
        <div className="card-title">
          <span className="skeleton sk-word" />
        </div>
        <div className="sk-line">
          <span className="skeleton sk-legend" />
        </div>
      </div>
      <span className="skeleton sk-plot" />
    </section>
  )
}

// The share card and the chart cards before their runs have answered (and while the charts' code loads): each
// holds its title, legend and plot at the size the loaded card has, so the page doesn't grow under
// the reader. The words are said here, once: the card's title above is the loaded one, or a bar.
export function ChartsSkeleton() {
  return (
    <>
      <span className="visually-hidden">Loading charts…</span>
      {/* The share card: its title, bar and legend. */}
      <section className="card chart-card share-card">
        <div className="card-title">
          <span className="skeleton sk-word" />
        </div>
        <span className="skeleton sk-share" />
        <div className="sk-line">
          <span className="skeleton sk-legend" />
        </div>
      </section>
      <div className="chart-grid">
        {[0, 1, 2].map((i) => (
          <ChartCardSkeleton key={i} />
        ))}
      </div>
    </>
  )
}

// The pipeline page before its pipeline has answered, in the page's own shape: the header's
// buttons, the summary card's three groups and its totals, the charts and the run history each
// hold their place, so nothing moves when the pipeline arrives. Bars only: every word here is one the
// loaded page shows in the same place.
export default function PipelineDetailSkeleton() {
  const can = useCan()
  const [params] = useSearchParams()
  const view = params.get('view') === 'charts' ? 'charts' : 'runs'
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
      {/* The view the address asks for, as the page will show it. */}
      <div className="list-card">
        <div className="table-filters">
          <div className="list-lead">
            {/* The charts' title names a count not known yet: a bar, its words said by the skeleton. */}
            {view === 'charts' ? (
              <div className="card-title">
                <span className="skeleton sk-word" />
              </div>
            ) : (
              <h2 className="card-title">Run history</h2>
            )}
          </div>
        </div>
        {view === 'charts' ? <ChartsSkeleton /> : <RunsTable runs={null} />}
      </div>
    </div>
  )
}
