import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { api, type SchemaChangeEvent } from '../api/client'
import { loadFailed } from '../lib/errors'
import { useLatestRequest } from '../lib/latest'
import { listStatus } from '../lib/listState'
import ErrorText from './ErrorText'
import Pagination from './Pagination'
import RefreshButton from './RefreshButton'
import SchemaChangeTable from './SchemaChangeTable'

// What runs changed in a pipeline's destination table, newest first, paged. The history ends, on
// its last page, where the pipeline was created.
export default function SchemaHistory({
  pipelineId,
  createdAt,
  page,
  pageSize,
  onPage,
  onPageSize,
  onRun,
  title,
  tools,
}: {
  pipelineId: string
  createdAt: string | null
  page: number
  pageSize: number
  onPage: (page: number) => void
  onPageSize: (size: number) => void
  // Shows that run in the run history; left out for someone who may not see runs opened.
  onRun: (runId: string) => void
  // The card's title, first in its toolbar, and what stands before Refresh there (the choice of
  // the part's view), as the run history takes them.
  title?: ReactNode
  tools?: ReactNode
}) {
  const [events, setEvents] = useState<SchemaChangeEvent[] | null>(null)
  const [total, setTotal] = useState(0)
  const [error, setError] = useState<string | null>(null)
  // Which page the rows on screen answer, as the run history keeps it.
  const [answered, setAnswered] = useState('')
  const asking = `${page}|${pageSize}`
  const begin = useLatestRequest()
  const load = useCallback(() => {
    const current = begin()
    return api
      .pipelineSchemaChanges(pipelineId, { limit: pageSize, offset: (page - 1) * pageSize })
      .then((p) => {
        if (!current()) return
        setEvents(p.items)
        setTotal(p.total)
        setError(null)
      })
      .catch((e) => {
        if (current()) setError(loadFailed('the schema history', e))
      })
      .finally(() => {
        if (current()) setAnswered(asking)
      })
  }, [pipelineId, page, pageSize, asking, begin])
  useEffect(() => {
    void load()
  }, [load])

  const busy = events !== null && answered !== asking
  const lastPage = events !== null && (page - 1) * pageSize + events.length >= total
  return (
    <>
      {error && <ErrorText>{error}</ErrorText>}
      <div className="list-card">
        <div className="table-filters">
          <div className="list-lead">
            {title}
            <RefreshButton what="schema history" onRefresh={load} />
          </div>
          <div className="list-actions">{tools}</div>
        </div>
        <p className="list-help">
          What runs changed in the destination table, newest first. A change stays here after its run is
          deleted from the run history.
        </p>
        <SchemaChangeTable
          events={events}
          loading={listStatus(events, error) === 'loading'}
          busy={busy}
          createdAt={lastPage ? createdAt : null}
          run={(runId) => (
            <button type="button" className="link" onClick={() => onRun(runId)}>
              View run
            </button>
          )}
        />
        <Pagination
          page={page}
          pageSize={pageSize}
          total={total}
          busy={busy}
          onPage={onPage}
          onPageSize={onPageSize}
        />
      </div>
    </>
  )
}
