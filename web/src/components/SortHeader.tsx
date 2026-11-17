import type { SortDir } from '../lib/sort'

// A column heading that sorts its table: a button in the `th`, with the order said to assistive
// tech by `aria-sort` on the heading and shown by an arrow. Only for a list that is whole in the
// browser; a paged list is sorted by the server or not at all, since sorting one page of it
// would look like the whole list in order.
export default function SortHeader({
  label,
  dir,
  onSort,
  className,
}: {
  label: string
  // The order this column is sorted in now; null when another column, or none, sorts the table.
  dir: SortDir | null
  onSort: () => void
  className?: string
}) {
  return (
    <th
      className={className}
      aria-sort={dir === 'asc' ? 'ascending' : dir === 'desc' ? 'descending' : undefined}
    >
      <button type="button" className={dir ? `th-sort on ${dir}` : 'th-sort'} onClick={onSort}>
        {label}
        {/* One arrow, turned for a descending order, so a change of direction turns it in place. */}
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="m6 14.5 6-6 6 6" />
        </svg>
      </button>
    </th>
  )
}
