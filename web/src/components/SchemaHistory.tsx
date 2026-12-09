import { useCallback, useEffect, useState } from 'react'
import { api, type SchemaChangeEvent } from '../api/client'
import { loadFailed } from '../lib/errors'
import { useLatestRequest } from '../lib/latest'
import { listStatus } from '../lib/listState'
import { changedWhen } from '../lib/schemaChanges'
import ErrorText from './ErrorText'
import Pagination from './Pagination'
import RefreshButton from './RefreshButton'
import SchemaChangeLine from './SchemaChangeLine'
import { SkeletonRows } from './Skeleton'

// What runs changed in a pipeline's destination table, newest first, a row a run. A change
// outlives the run that made it: once that run is deleted, the row says so in place of the link.
// The history ends, on its last page, where the pipeline was created.
export default function SchemaHistory({
  pipelineId,
  createdAt,
  page,
  pageSize,
  onPage,
  onPageSize,
  onRun,
}: {
  pipelineId: string
  createdAt: string | null
  page: number
  pageSize: number
  onPage: (page: number) => void
  onPageSize: (size: number) => void
  // Shows that run in the run history; left out for someone who may not see runs opened.
  onRun: (runId: string) => void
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
          <div className="list-actions">
            <RefreshButton what="schema history" onRefresh={load} />
          </div>
        </div>
        <p className="list-help">
          What runs changed in the destination table, newest first. A change stays here after its run is
          deleted from the run history.
        </p>
        <div className="table-scroll">
          <table className="grid" aria-busy={busy || undefined}>
            <thead>
              <tr>
                <th>When</th>
                <th className="grow">Changes</th>
                <th>Run</th>
              </tr>
            </thead>
            <tbody>
              {(events ?? []).map((e) => (
                <tr key={e.id}>
                  <td className="when">{changedWhen(e.changed_at)}</td>
                  <td className="grow reason" data-label="Changes">
                    <ul className="schema-changes">
                      {e.changes.map((c) => (
                        <li key={`${c.column}-${c.change}`}>
                          <SchemaChangeLine change={c} />
                        </li>
                      ))}
                    </ul>
                  </td>
                  <td data-label="Run">
                    {e.run_id ? (
                      <button type="button" className="link" onClick={() => onRun(e.run_id ?? '')}>
                        View run
                      </button>
                    ) : (
                      <span className="muted">No longer kept</span>
                    )}
                  </td>
                </tr>
              ))}
              {lastPage && createdAt && (
                <tr>
                  <td className="when">{changedWhen(createdAt)}</td>
                  <td className="grow reason" data-label="Changes">
                    Pipeline created
                  </td>
                  <td className="muted" data-label="Run">
                    —
                  </td>
                </tr>
              )}
              {listStatus(events, error) === 'loading' && <SkeletonRows />}
            </tbody>
          </table>
        </div>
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
