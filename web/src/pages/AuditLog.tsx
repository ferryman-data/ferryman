import { Fragment, useEffect, useState } from 'react'
import { api, type AuditEvent } from '../api/client'
import Pagination from '../components/Pagination'
import Select from '../components/Select'
import { AUDIT_AREAS, actionLabel, actorText, detailText, targetText } from '../lib/audit'
import { loadFailed } from '../lib/errors'
import { listStatus } from '../lib/listState'
import { useLatestRequest } from '../lib/latest'
import { useListParams } from '../lib/listParams'
import { exactWhen, shortWhen } from '../lib/runs'
import { FullText } from '../components/Tooltip'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'

export default function AuditLog() {
  const [events, setEvents] = useState<AuditEvent[] | null>(null)
  const [total, setTotal] = useState(0)
  const url = useListParams()
  const { page, pageSize } = url
  const area = url.get('area')
  const [error, setError] = useState<string | null>(null)
  // The one event opened to show what its row shortens: the exact time, the full target id, and
  // the whole detail.
  const [open, setOpen] = useState<string | null>(null)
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
      {error && <ErrorText>{error}</ErrorText>}
      <div className="table-filters">
        <div className="pager-filter">
          <span>Area</span>
          <Select
            ariaLabel="Filter by area"
            value={area}
            options={AUDIT_AREAS}
            onChange={(v) => url.set({ area: v, page: null })}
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
            {status === 'empty' &&
              (area ? (
                <EmptyRow
                  colSpan={5}
                  title="No events match this filter"
                  clear={{ label: 'Clear filter', onClick: () => url.set({ area: null, page: null }) }}
                />
              ) : (
                <EmptyRow colSpan={5} title="No events yet" />
              ))}
            {(events ?? []).map((e) => {
              const detail = detailText(e)
              const isOpen = open === e.id
              const toggle = () => setOpen(isOpen ? null : e.id)
              return (
                <Fragment key={e.id}>
                  <tr className="clickable" onClick={toggle}>
                    <td className="mono">
                      <button
                        type="button"
                        className="row-toggle"
                        aria-expanded={isOpen}
                        aria-controls={`audit-${e.id}`}
                        onClick={(ev) => {
                          ev.stopPropagation()
                          toggle()
                        }}
                      >
                        {shortWhen(e.created_at)}
                      </button>
                    </td>
                    <td data-label="Who">{actorText(e)}</td>
                    <td data-label="Action">{actionLabel(e.action)}</td>
                    <FullText text={targetText(e)}>
                      <td className="grow" data-label="Target">
                        {targetText(e)}
                      </td>
                    </FullText>
                    {/* A sign-in or a create has no details: its phone card showed the label over nothing. */}
                    <td
                      className={detail ? 'muted card-full' : 'muted card-hide'}
                      data-label={detail ? 'Details' : undefined}
                    >
                      <FullText text={detail}>
                        <span className="cap">{detail}</span>
                      </FullText>
                    </td>
                  </tr>
                  {isOpen && (
                    <tr id={`audit-${e.id}`}>
                      <td colSpan={5}>
                        <div className="row-detail">
                          <div className="phases">
                            <div>
                              <span className="k">Time</span>
                              <span className="v">{exactWhen(e.created_at)}</span>
                            </div>
                            {e.target_id && (
                              <div>
                                <span className="k">Target id</span>
                                <span className="v mono">{e.target_id}</span>
                              </div>
                            )}
                          </div>
                          {e.detail && (
                            <div>
                              <div className="sect">Details</div>
                              <pre className="err-detail">{JSON.stringify(e.detail, null, 2)}</pre>
                            </div>
                          )}
                        </div>
                      </td>
                    </tr>
                  )}
                </Fragment>
              )
            })}
          </tbody>
        </table>
      </div>
      <Pagination
        page={page}
        pageSize={pageSize}
        total={total}
        onPage={(n) => url.set({ page: n })}
        // Back to the first page: a deep page can land past the end of the new paging.
        onPageSize={(n) => url.set({ size: n, page: null })}
      />
    </div>
  )
}
