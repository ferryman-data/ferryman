import { PAGE_SIZES, pageCount, pageRange } from '../lib/pagination'

interface Props {
  page: number
  pageSize: number
  total: number
  onPage: (page: number) => void
  onPageSize: (size: number) => void
}

export default function Pagination({ page, pageSize, total, onPage, onPageSize }: Props) {
  const pages = pageCount(total, pageSize)
  const { from, to } = pageRange(page, pageSize, total)
  const atStart = page <= 1
  const atEnd = page >= pages

  return (
    <div className="pager">
      <label className="pager-size">
        Rows
        <select value={pageSize} onChange={(e) => onPageSize(Number(e.target.value))}>
          {PAGE_SIZES.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
      </label>

      <span className="pager-range mono">
        {total > 0 ? `${from}–${to} of ${total}` : '0 of 0'}
      </span>

      <div className="pager-nav">
        <button type="button" className="btn-ghost" disabled={atStart} onClick={() => onPage(1)}>
          First
        </button>
        <button
          type="button"
          className="btn-ghost"
          disabled={atStart}
          onClick={() => onPage(page - 1)}
        >
          Prev
        </button>
        <span className="pager-page mono">
          {page} / {pages}
        </span>
        <button
          type="button"
          className="btn-ghost"
          disabled={atEnd}
          onClick={() => onPage(page + 1)}
        >
          Next
        </button>
        <button type="button" className="btn-ghost" disabled={atEnd} onClick={() => onPage(pages)}>
          Last
        </button>
      </div>
    </div>
  )
}
