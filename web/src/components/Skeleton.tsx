// What stands in for content before its first answer: grey bars in the content's shape, so the
// page keeps its layout when the data arrives. Still, never animated, and shown only once the
// wait is long enough to notice (--dur-wait, in index.css). The words are for assistive tech
// and for a reader who meets the bars with styles off.

// A list table's rows. `columns` is the table's column count, as its header has them.
export function SkeletonRows({
  columns,
  rows = 5,
  label = 'Loading…',
}: {
  columns: number
  rows?: number
  label?: string
}) {
  return (
    <>
      {Array.from({ length: rows }, (_, r) => (
        <tr key={r} className="skeleton-row">
          {Array.from({ length: columns }, (_, c) => (
            <td key={c}>
              {r === 0 && c === 0 && <span className="visually-hidden">{label}</span>}
              <span className="skeleton" />
            </td>
          ))}
        </tr>
      ))}
    </>
  )
}

// Anything that isn't a table: a page's form or detail, a pane, a tree's level, a chart.
export function SkeletonBlock({ lines = 3, label = 'Loading…' }: { lines?: number; label?: string }) {
  return (
    <div className="skeleton-block">
      <span className="visually-hidden">{label}</span>
      {Array.from({ length: lines }, (_, i) => (
        <span key={i} className="skeleton" />
      ))}
    </div>
  )
}
