import { useEffect } from 'react'
import { PAGE_SIZES, pageCount, pageRange } from '../lib/pagination'
import Select from './Select'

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

  // A filter or a cancel can shrink the result under a deep page, which left an empty table
  // under a page that no longer exists; move to the last one that does.
  useEffect(() => {
    if (total > 0 && page > pages) onPage(pages)
  }, [total, page, pages, onPage])

  return (
    <div className="pager">
      <div className="pager-size">
        <span>Rows</span>
        <Select
          ariaLabel="Rows per page"
          value={String(pageSize)}
          options={PAGE_SIZES.map((n) => ({ value: String(n), label: String(n) }))}
          onChange={(v) => onPageSize(Number(v))}
        />
      </div>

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
