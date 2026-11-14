import { useLayoutEffect, useRef, useState } from 'react'

// What stands in for content before its first answer: grey bars in the content's shape, so the
// page keeps its layout when the data arrives. Still, never animated, and shown only once the
// wait is long enough to notice (--dur-wait, in index.css). The words are for assistive tech
// and for a reader who meets the bars with styles off.

// The classes that decide where a column shows (index.css): a skeleton cell takes its heading's,
// so it is hidden wherever the real cell would be.
const TIERS = ['wide-col', 'opt-col', 'card-hide', 'actions-cell']

// A list table's rows. The cells come from the table's own header, read before the first
// paint: one for each heading, in its tier, so the bars sit under the headings on screen at
// any width and the count can't drift from the header's.
export function SkeletonRows({ rows = 5, label = 'Loading…' }: { rows?: number; label?: string }) {
  const first = useRef<HTMLTableRowElement>(null)
  const [columns, setColumns] = useState<string[]>([])
  useLayoutEffect(() => {
    const heads = first.current?.closest('table')?.querySelectorAll('thead th') ?? []
    setColumns([...heads].map((th) => TIERS.filter((tier) => th.classList.contains(tier)).join(' ')))
  }, [])
  return (
    <>
      {Array.from({ length: rows }, (_, r) => (
        <tr key={r} ref={r === 0 ? first : undefined} className="skeleton-row">
          {columns.map((tier, c) => (
            <td key={c} className={tier || undefined}>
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
