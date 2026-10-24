import { useEffect, useState } from 'react'
import { api, type AuditEvent } from '../api/client'
import Pagination from '../components/Pagination'
import Select from '../components/Select'
import { AUDIT_AREAS, actionLabel, actorText, detailText, targetText } from '../lib/audit'
import { loadFailed } from '../lib/errors'
import { listStatus } from '../lib/listState'
import { useLatestRequest } from '../lib/latest'
import { DEFAULT_PAGE_SIZE } from '../lib/pagination'
import { shortWhen } from '../lib/runs'

export default function AuditLog() {
  const [events, setEvents] = useState<AuditEvent[] | null>(null)
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE)
  const [area, setArea] = useState('')
  const [error, setError] = useState<string | null>(null)
  const beginRequest = useLatestRequest()

  useEffect(() => {
    const isCurrent = beginRequest()
    api
      .listAudit({ limit: pageSize, offset: (page - 1) * pageSize, action: area || undefined })
      .then((p) => {
        if (!isCurrent()) return
        setEvents(p.items)
        setTotal(p.total)
        setError(null)
      })
      .catch((e) => {
        if (isCurrent()) setError(loadFailed('the audit log', e))
      })
  }, [page, pageSize, area, beginRequest])

  const status = listStatus(events, error)

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Audit log</h1>
          <span className="subtitle">Who changed what, newest first. Reading is not recorded.</span>
        </div>
      </div>
      {error && <p className="error">{error}</p>}
      <div className="table-filters">
        <div className="pager-filter">
          <span>Area</span>
          <Select
            ariaLabel="Filter by area"
            value={area}
            options={AUDIT_AREAS}
            onChange={(v) => {
              setArea(v)
              setPage(1)
            }}
          />
        </div>
      </div>
      <div className="table-scroll">
        <table className="grid">
          <thead>
            <tr>
              <th>When</th>
              <th>Who</th>
              <th>Action</th>
              <th className="grow">Target</th>
              <th>Details</th>
            </tr>
          </thead>
          <tbody>
            {status === 'loading' && (
              <tr>
                <td colSpan={5} className="muted">
                  Loading…
                </td>
              </tr>
            )}
            {status === 'empty' && (
              <tr>
                <td colSpan={5} className="muted">
                  {area ? (
                    <>
                      No events match this filter ·{' '}
                      <button type="button" className="link" onClick={() => setArea('')}>
                        Clear filter
                      </button>
                    </>
                  ) : (
                    'No events yet.'
                  )}
                </td>
              </tr>
            )}
            {(events ?? []).map((e) => {
              const detail = detailText(e)
              return (
                <tr key={e.id}>
                  <td className="mono" title={e.created_at}>
                    {shortWhen(e.created_at)}
                  </td>
                  <td data-label="Who">{actorText(e)}</td>
                  <td data-label="Action">{actionLabel(e.action)}</td>
                  <td className="grow" data-label="Target" title={e.target_id ?? undefined}>
                    {targetText(e)}
                  </td>
                  {/* A sign-in or a create has no details: its phone card showed the label over nothing. */}
                  <td
                    className={detail ? 'muted card-full' : 'muted card-hide'}
                    data-label={detail ? 'Details' : undefined}
                  >
                    <span className="cap" title={e.detail ? JSON.stringify(e.detail) : undefined}>
                      {detail}
                    </span>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      <Pagination
        page={page}
        pageSize={pageSize}
        total={total}
        onPage={setPage}
        onPageSize={(n) => {
          setPageSize(n)
          setPage(1)
        }}
      />
    </div>
  )
}
