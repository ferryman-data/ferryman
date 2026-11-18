import type { ReactNode } from 'react'

// One figure of the metric cards or a metric strip: its label, the figure and a note under it.
// Until its figure has answered it is `loading`: a bar where the figure goes and another where the
// note does, the words visually hidden, and the line along its bottom edge that a loading Select
// has (index.css, .cell.busy), so every card says the same thing in the same way. A figure whose
// load failed is not loading: the caller passes "—" and a note saying so.
export default function MetricCell({
  label,
  value,
  sub,
  tone,
  loading = false,
}: {
  label: string
  value: ReactNode
  sub: ReactNode
  tone?: 'ok' | 'fail'
  loading?: boolean
}) {
  return (
    <div className={loading ? 'cell busy' : 'cell'} aria-busy={loading || undefined}>
      <div className="k">{label}</div>
      <div className={tone && !loading ? `n ${tone}` : 'n'}>
        {loading ? (
          <>
            <span className="visually-hidden">Loading…</span>
            <span className="skeleton sk-figure" />
          </>
        ) : (
          value
        )}
      </div>
      <div className="sub">{loading ? <span className="skeleton" /> : sub}</div>
    </div>
  )
}
