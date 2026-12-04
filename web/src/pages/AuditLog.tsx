import { Fragment, useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type AuditEvent } from '../api/client'
import Pagination from '../components/Pagination'
import Select from '../components/Select'
import { useCan } from '../auth/permissions'
import NameFilter from '../components/NameFilter'
import {
  AUDIT_AREAS,
  actionLabel,
  actorText,
  dayStart,
  justAfter,
  detailText,
  targetPage,
  targetText,
} from '../lib/audit'
import { saveText, toCsv } from '../lib/csv'
import { loadFailed } from '../lib/errors'
import { listStatus } from '../lib/listState'
import { useLatestRequest } from '../lib/latest'
import { useListParams } from '../lib/listParams'
import { leaving } from '../lib/useLeave'
import { exactWhen, shortWhen } from '../lib/runs'
import { FullText } from '../components/Tooltip'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import { SkeletonRows } from '../components/Skeleton'
import RefreshButton from '../components/RefreshButton'
import BusyLabel from '../components/BusyLabel'

// A page of the download is the most the API gives at once; past the limit the file says it
// holds the newest part, and the dates narrow the rest.
const EXPORT_PAGE = 200
const EXPORT_LIMIT = 10_000

export default function AuditLog() {
  const [events, setEvents] = useState<AuditEvent[] | null>(null)
  const [total, setTotal] = useState(0)
  // Which page and filters the rows on screen answer: until they answer what is asked now, the
  // table keeps them and says it is being read again.
  const [answered, setAnswered] = useState('')
  const url = useListParams()
  const { page, pageSize } = url
  const area = url.get('area')
  const who = url.get('who')
  const target = url.get('target')
  const from = url.get('from')
  const to = url.get('to')
  const can = useCan()
  // What the filters ask of the server, the same for the page shown and for the download.
  const asked = useMemo(
    () => ({
      action: area || undefined,
      who: who.trim() || undefined,
      target: target.trim() || undefined,
      since: from ? dayStart(from) : undefined,
      until: to ? dayStart(to, 1) : undefined,
    }),
    [area, who, target, from, to],
  )
  const filtered = Boolean(area || who.trim() || target.trim() || from || to)
  const [download, setDownload] = useState<{ busy: boolean; said: string; failed?: boolean }>({
    busy: false,
    said: '',
  })
  const [error, setError] = useState<string | null>(null)
  // The one event opened to show what its row shortens: the exact time, the full target id, and
  // the whole detail.
  const [open, setOpen] = useState<string | null>(null)
  const beginRequest = useLatestRequest()

  const asking = JSON.stringify([asked, page, pageSize])
  const load = useCallback(() => {
    const isCurrent = beginRequest()
    return api
      .listAudit({ ...asked, limit: pageSize, offset: (page - 1) * pageSize })
      .then((p) => {
        if (!isCurrent()) return
        setEvents(p.items)
        setTotal(p.total)
        setError(null)
      })
      .catch((e) => {
        if (isCurrent()) setError(loadFailed('the audit log', e))
      })
      .finally(() => {
        if (isCurrent()) setAnswered(asking)
      })
  }, [page, pageSize, asked, asking, beginRequest])
  useEffect(() => {
    void load()
  }, [load])

  const status = listStatus(events, error)

  // Every event the filters match, not the page on screen: an auditor wants the week, not ten
  // rows. Read a page at a time, the most the API gives, up to a limit said when it is reached.
  const downloadCsv = async () => {
    setDownload({ busy: true, said: 'Preparing the download…' })
    try {
      const rows: AuditEvent[] = []
      let all = 0
      // The newest event of the first page ends the range for the rest: the log only grows, so
      // an event recorded while this runs would otherwise push every later page down by one,
      // and a row would be saved twice.
      let until = asked.until
      do {
        const part = await api.listAudit({ ...asked, until, limit: EXPORT_PAGE, offset: rows.length })
        if (rows.length === 0) {
          all = part.total
          if (part.items.length > 0) until = justAfter(part.items[0].created_at)
        }
        rows.push(...part.items)
        if (part.items.length === 0) break
      } while (rows.length < all && rows.length < EXPORT_LIMIT)
      const kept = rows.slice(0, EXPORT_LIMIT)
      saveText(
        'ferryman-audit-log.csv',
        toCsv(
          ['When (UTC)', 'Who', 'Kind', 'Action', 'Target type', 'Target', 'Target id', 'Details'],
          kept.map((e) => [
            e.created_at,
            e.actor_name,
            e.actor_kind,
            e.action,
            e.target_type,
            e.target_name,
            e.target_id,
            e.detail ? JSON.stringify(e.detail) : null,
          ]),
        ),
      )
      const count = `${kept.length.toLocaleString('en-US')} ${kept.length === 1 ? 'event' : 'events'}`
      setDownload({
        busy: false,
        said:
          all > kept.length
            ? `Downloaded the newest ${count} of ${all.toLocaleString('en-US')}. Narrow the dates for the rest.`
            : `Downloaded ${count}.`,
      })
    } catch (e) {
      setDownload({ busy: false, failed: true, said: loadFailed('the audit log', e) })
    }
  }

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Audit log</h1>
          <span className="subtitle">Who changed what, newest first. Reading is not recorded.</span>
        </div>
      </div>
      {/* The download's outcome, over the card whose toolbar has its button, and there from the start so it is announced. */}
      <p role="status" className={download.failed ? 'error small' : 'muted small'}>
        {download.said}
      </p>
      {error && <ErrorText>{error}</ErrorText>}
      <div className="list-card">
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
          <NameFilter
            word="Who"
            ariaLabel="Filter by who made the change"
            value={who}
            onChange={(v) => url.set({ who: v, page: null })}
          />
          <NameFilter
            word="Target"
            ariaLabel="Filter by target name"
            value={target}
            onChange={(v) => url.set({ target: v, page: null })}
          />
          <label className="pager-filter">
            <span>From</span>
            <input
              type="date"
              aria-label="From this day"
              value={from}
              max={to || undefined}
              onChange={(e) => url.set({ from: e.target.value, page: null })}
            />
          </label>
          <label className="pager-filter">
            <span>To</span>
            <input
              type="date"
              aria-label="To this day"
              value={to}
              min={from || undefined}
              onChange={(e) => url.set({ to: e.target.value, page: null })}
            />
          </label>
          <div className="list-actions">
            <RefreshButton what="the audit log" onRefresh={load} />
            <button
              type="button"
              className="btn-secondary"
              disabled={download.busy}
              onClick={() => void downloadCsv()}
            >
              <BusyLabel busy={download.busy} doing="Preparing…">
                Download CSV
              </BusyLabel>
            </button>
          </div>
        </div>
        <div className="table-scroll">
          <table className="grid" aria-busy={(events !== null && answered !== asking) || undefined}>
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
              {status === 'loading' && <SkeletonRows />}
              {status === 'empty' &&
                (filtered ? (
                  <EmptyRow
                    colSpan={5}
                    title="No events match these filters"
                    clear={{
                      label: 'Clear filters',
                      onClick: () =>
                        url.set({ area: null, who: null, target: null, from: null, to: null, page: null }),
                    }}
                  />
                ) : (
                  <EmptyRow colSpan={5} title="No events yet" />
                ))}
              {(events ?? []).map((e) => {
                const detail = detailText(e)
                const link = targetPage(e)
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
                          {link && can(link.needs) ? (
                            <Link to={link.to} className="link" onClick={(ev) => ev.stopPropagation()}>
                              {targetText(e)}
                            </Link>
                          ) : (
                            targetText(e)
                          )}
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
                      <tr id={`audit-${e.id}`} ref={leaving}>
                        <td colSpan={5}>
                          <div className="row-open">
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
          busy={events !== null && answered !== asking}
          onPage={(n) => url.set({ page: n })}
          // Back to the first page: a deep page can land past the end of the new paging.
          onPageSize={(n) => url.set({ size: n, page: null })}
        />
      </div>
    </div>
  )
}
