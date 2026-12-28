import { lazy, useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type Process, type Processes as Answer, type QueueWait } from '../api/client'
import { useCan } from '../auth/permissions'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import MetricCell from '../components/MetricCell'
import Notice from '../components/Notice'
import { ChartBoundary } from '../components/ErrorBoundary'
import RefreshButton from '../components/RefreshButton'
import { ChartCardSkeleton } from '../components/PipelineDetailSkeleton'
import { SkeletonRows } from '../components/Skeleton'
import Tooltip, { FullText } from '../components/Tooltip'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { useLatestRequest } from '../lib/latest'
import { listStatus } from '../lib/listState'
import {
  count,
  cpuText,
  memoryText,
  ROLE_LABEL,
  ROLE_TONE,
  span,
  stoppages,
  summary,
  tickErrorsText,
  tickText,
  workLink,
  workName,
} from '../lib/processes'
import { exactWhen, statusLabel } from '../lib/runs'

const QueueWaitChart = lazy(() =>
  import('../components/RunCharts').then((m) => ({ default: m.QueueWaitChart })),
)
import { usePolling } from '../lib/usePolling'
import TableScroll from '../components/TableScroll'

// A heartbeat is seconds apart, so asking more often than this shows nothing new.
const POLL_MS = 5000
// The queue wait is by the hour: asked for apart, and far less often.
const QUEUE_WAIT_POLL_MS = 60_000

// Whether a process responds: an arrow up in --ok or down in --danger, in a round well before its
// name, told apart by its direction as much as its color. Its words are its name for assistive tech, and its tooltip on hover.
function UpDown({ up }: { up: boolean }) {
  const words = up ? 'Running' : 'Not responding'
  return (
    <Tooltip text={words}>
      <span className={up ? 'updown' : 'updown down'} role="img" aria-label={words}>
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d={up ? 'M12 19V5M6 11l6-6 6 6' : 'M12 5v14M6 13l6 6 6-6'} />
        </svg>
      </span>
    </Tooltip>
  )
}

// Processes (#583): each scheduler and worker of the deployment as its own heartbeat reports it,
// what each worker holds now, and what is waiting for one. Read from the database, so it can't
// say that the API or the database is down: the foot says so.
export default function Processes() {
  const can = useCan()
  const [answer, setAnswer] = useState<Answer | null>(null)
  const [error, setErrorFor] = useErrorSlots()
  const beginRequest = useLatestRequest()
  const [queueWait, setQueueWait] = useState<QueueWait | null>(null)
  const beginQueueWait = useLatestRequest()
  const loadQueueWait = useCallback(() => {
    const isCurrent = beginQueueWait()
    api
      .queueWait()
      .then((a) => {
        if (!isCurrent()) return
        setQueueWait(a)
        setErrorFor('queueWait', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('queueWait', loadFailed('the queue wait', e))
      })
  }, [beginQueueWait, setErrorFor])
  useEffect(loadQueueWait, [loadQueueWait])
  usePolling(loadQueueWait, true, QUEUE_WAIT_POLL_MS)

  // Whether the newest request is still unanswered. A poll waits for it: each request supersedes
  // the one before it, so polls sent faster than the API answers would each discard the last,
  // and the page would go on showing a process as running long after it stopped. Only the newest
  // counts: a request Refresh superseded may never answer, and must not stop the polls for good.
  const waiting = useRef(false)

  const load = useCallback(() => {
    const isCurrent = beginRequest()
    waiting.current = true
    return api
      .processes()
      .then((a) => {
        if (!isCurrent()) return
        setAnswer(a)
        setErrorFor('processes', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('processes', loadFailed('the processes', e))
      })
      .finally(() => {
        if (isCurrent()) waiting.current = false
      })
  }, [beginRequest, setErrorFor])
  useEffect(() => {
    void load()
  }, [load])
  // Always in flight, before a first answer too: a process that stops is exactly what the page is
  // open to see, and a first request that failed is asked again.
  const poll = useCallback(() => {
    if (!waiting.current) void load()
  }, [load])
  usePolling(poll, true, POLL_MS)

  const rows = answer?.processes ?? null
  const s = answer ? summary(answer) : null
  const loading = answer === null && !error
  const figure = (n: number | undefined) => (n === undefined ? '—' : n.toLocaleString('en-US'))
  const queue = answer?.queue

  const doing = (p: Process, checkedAt: string) => {
    if (p.role === 'SCHEDULER') {
      const text = [tickText(p, checkedAt), tickErrorsText(p)].filter(Boolean).join(' · ')
      return (
        <FullText text={text}>
          <span className="cap">{text}</span>
        </FullText>
      )
    }
    if (p.work.length === 0) return <span className="muted">{p.responding ? 'Idle' : '—'}</span>
    const [first, ...rest] = p.work
    const link = workLink(first)
    const name = workName(first)
    const others = rest.length ? ` · and ${count(rest.length, 'other', 'others')}` : ''
    // A worker that went silent still holds its run until the scheduler takes it back: how long
    // it has "run" says nothing by then. `since` is when the run started, not when it reached
    // this status: a run that extracted for an hour has not been merging for one.
    const before = p.responding ? '' : 'Still holds '
    const after =
      (p.responding
        ? ` · ${statusLabel(first.status)}${first.since ? `, started ${span(first.since, checkedAt)} ago` : ''}`
        : '') + others
    return (
      <FullText text={before + name + after}>
        <span className="cap">
          {before}
          {link && can(link.needs) ? (
            <Link to={link.to} className="link">
              {name}
            </Link>
          ) : (
            name
          )}
          {after}
        </span>
      </FullText>
    )
  }

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Processes</h1>
          <span className="subtitle">
            The scheduler and the workers of this deployment, and what each is doing now.
          </span>
        </div>
      </div>
      {error && <ErrorText>{error}</ErrorText>}
      {answer &&
        stoppages(answer).map((stop) => (
          <Notice key={stop.title} tone="warn" title={stop.title} role="status">
            <p>{stop.body}</p>
          </Notice>
        ))}
      <div className="metric-cards">
        <MetricCell
          label="Schedulers"
          value={figure(s?.schedulers)}
          tone={s && s.schedulers === 0 ? 'fail' : undefined}
          sub={
            s
              ? s.silentSchedulers
                ? `${figure(s.silentSchedulers)} not responding`
                : 'responding'
              : 'not loaded'
          }
          loading={loading}
        />
        <MetricCell
          label="Workers"
          value={figure(s?.workers)}
          tone={s && s.workers === 0 ? 'fail' : undefined}
          sub={
            s
              ? `${figure(s.busyWorkers)} busy${s.silentWorkers ? ` · ${figure(s.silentWorkers)} not responding` : ''}`
              : 'not loaded'
          }
          loading={loading}
        />
        <MetricCell
          label="Waiting for a worker"
          value={figure(s?.waiting)}
          sub={
            answer && queue && s
              ? queue.oldest_waiting_since
                ? `oldest for ${span(queue.oldest_waiting_since, answer.checked_at)} · ${figure(s.running)} running`
                : `${figure(s.running)} running`
              : 'not loaded'
          }
          loading={loading}
        />
        <MetricCell
          label="Alerts to send"
          value={figure(queue?.alerts_pending)}
          sub={
            answer && queue
              ? queue.oldest_pending_alert_since
                ? `oldest for ${span(queue.oldest_pending_alert_since, answer.checked_at)}`
                : 'none waiting'
              : 'not loaded'
          }
          loading={loading}
        />
      </div>
      {/* Drawn only once some run has started in the day: a chart of nothing says nothing. */}
      {queueWait?.hours.some((h) => h.runs > 0) && (
        <div className="chart-grid">
          <ChartBoundary loading={<ChartCardSkeleton label="Loading the queue wait…" />}>
            <QueueWaitChart hours={queueWait.hours} />
          </ChartBoundary>
        </div>
      )}
      <div className="list-card">
        <div className="table-filters">
          <div className="list-lead">
            <RefreshButton what="the processes" onRefresh={load} />
          </div>
        </div>
        <TableScroll>
          <table className="grid">
            <thead>
              <tr>
                <th>Process</th>
                <th>Role</th>
                <th className="grow">Activity</th>
                <th>Last seen</th>
                <th className="num">Memory</th>
                <th className="num">CPU</th>
                <th className="opt-col">Running for</th>
                <th className="wide-col">Version</th>
              </tr>
            </thead>
            <tbody>
              {answer &&
                answer.processes.map((p) => (
                  <tr key={p.id}>
                    <td>
                      <span className="updown-name">
                        <UpDown up={p.responding} />
                        <FullText text={p.name}>
                          <span className="cap">{p.name}</span>
                        </FullText>
                      </span>
                    </td>
                    <td data-label="Role">
                      <span className={`tag word ${ROLE_TONE[p.role]}`}>{ROLE_LABEL[p.role]}</span>
                    </td>
                    <td className="grow" data-label="Activity">
                      {doing(p, answer.checked_at)}
                    </td>
                    <td data-label="Last seen">{span(p.last_seen_at, answer.checked_at)} ago</td>
                    <td className="num" data-label="Memory">
                      {memoryText(p)}
                    </td>
                    <td className="num" data-label="CPU">
                      {cpuText(p)}
                    </td>
                    <td className="opt-col" data-label="Running for">
                      {p.responding ? (
                        span(p.started_at, answer.checked_at)
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                    <td className="wide-col" data-label="Version">
                      {p.version}
                    </td>
                  </tr>
                ))}
              {listStatus(rows, error) === 'loading' && <SkeletonRows />}
              {listStatus(rows, error) === 'empty' && (
                <EmptyRow colSpan={8} title="No scheduler or worker has reported">
                  Each one lists itself here within a minute of starting.
                </EmptyRow>
              )}
            </tbody>
          </table>
        </TableScroll>
        <div className="list-foot">
          <span>
            {answer
              ? `${count(answer.processes.length, 'process', 'processes')} · read ${exactWhen(answer.checked_at)}`
              : ''}
          </span>
          {answer && (
            <span>
              A process shows as not responding after {answer.silent_after_seconds.toLocaleString('en-US')}{' '}
              seconds without a heartbeat, and leaves the list a day later. Memory and CPU are the process's
              own, as of its last heartbeat: CPU is a share of one core, so several threads can pass 100%.
              This page is read from the database: it can't show that the API or the database is down.
            </span>
          )}
        </div>
      </div>
    </div>
  )
}
