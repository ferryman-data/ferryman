import type { ReactNode } from 'react'
import Breadcrumb from './Breadcrumb'

// A job's page, or a job run's, before it has answered, in the page's own shape: the header's
// buttons, the card of figures, then the page's own cards (`children`), each holding its place so
// nothing moves when the answer arrives. Bars only, on the cards the loaded page has and never on
// the page's background: every word here is one the loaded page shows in the same place.
export default function JobPageSkeleton({
  buttons,
  named = 0,
  figures,
  children,
}: {
  // As many header buttons as this viewer will get: the icons, then those with their name on.
  buttons: number
  named?: number
  // The cells of the card of figures.
  figures: number
  children: ReactNode
}) {
  const bars = (n: number) => Array.from({ length: n }, (_, i) => i)
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb trail={[{ label: 'Jobs', to: '/jobs' }]} />
          <span className="subtitle">
            <span className="visually-hidden">Loading…</span>
            <span className="skeleton sk-word" />
          </span>
        </div>
        <div className="row-actions">
          {bars(buttons).map((i) => (
            <span key={i} className="skeleton sk-button" />
          ))}
          {bars(named).map((i) => (
            <span key={i} className="skeleton sk-action" />
          ))}
        </div>
      </div>
      <div className="card job-figures">
        <div className="figure-strip">
          {bars(figures).map((i) => (
            <div key={i}>
              <div className="k sk-line">
                <span className="skeleton sk-word" />
              </div>
              <div className="v">
                <span className="skeleton sk-phrase" />
              </div>
              <div className="note sk-line">
                <span className="skeleton sk-word" />
              </div>
            </div>
          ))}
        </div>
      </div>
      {children}
    </div>
  )
}

// The flow's tray in a job's card, before its steps are known.
export function FlowSkeleton() {
  return <span className="skeleton sk-flow" />
}
