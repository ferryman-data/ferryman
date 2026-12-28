import { DisableIcon, EditIcon, EnableIcon, PlusIcon } from '../components/ActionIcons'
import { TestIcon } from '../components/TestIcons'
import Segmented from '../components/Segmented'
import FieldHelp from '../components/FieldHelp'
import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type AlertChannel, type AlertDelivery } from '../api/client'
import { useCan } from '../auth/permissions'
import ConfirmDialog from '../components/ConfirmDialog'
import DeleteButton from '../components/DeleteButton'
import Pagination from '../components/Pagination'
import Tooltip, { FullText } from '../components/Tooltip'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { useLatestRequest } from '../lib/latest'
import { listStatus } from '../lib/listState'
import { useListParams } from '../lib/listParams'
import { usePolling } from '../lib/usePolling'
import Select from '../components/Select'
import { shortWhen } from '../lib/runs'
import { useToast } from '../toast/ToastContext'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import { SkeletonRows } from '../components/Skeleton'
import RefreshButton from '../components/RefreshButton'
import TableScroll from '../components/TableScroll'

const FORMATS = [
  { value: 'slack', label: 'Slack', hint: 'A text line; Slack and Mattermost incoming webhooks take it.' },
  { value: 'json', label: 'JSON', hint: 'The whole event, for a receiver of your own.' },
]

const EVENTS: Record<string, string> = {
  run_failed: 'Failed',
  recovered: 'Recovered',
  sla_missed: 'SLA missed',
  sla_met: 'SLA met',
  job_failed: 'Job failed',
  job_recovered: 'Job recovered',
  job_waiting: 'Job waiting',
  api_key_expiring: 'API key expiring',
  test: 'Test',
}

const STATUS: Record<AlertDelivery['status'], [string, string]> = {
  sent: ['pill ok', 'Sent'],
  // Waiting to be sent or retried, not in flight: no pulse.
  pending: ['pill waiting', 'Pending'],
  failed: ['pill fail', 'Not delivered'],
}

// How often a pending delivery is asked about.
const PENDING_POLL_MS = 15_000

const isDeliveryStatus = (v: string) => Object.hasOwn(STATUS, v)

export default function Alerts() {
  const can = useCan()
  const canPipelines = can('pipelines:view')
  const toast = useToast()
  const [channels, setChannels] = useState<AlertChannel[] | null>(null)
  const [deliveries, setDeliveries] = useState<AlertDelivery[] | null>(null)
  const [total, setTotal] = useState(0)
  // Which page and filter the sent alerts on screen answer: until they answer what is asked
  // now, the table keeps them and says it is being read again. A poll asks the same thing.
  const [answered, setAnswered] = useState('')
  // The sent alerts' paging and filter, in the address as every paged list's are.
  const list = useListParams()
  const { page, pageSize } = list
  const sentStatus = isDeliveryStatus(list.get('status'))
    ? (list.get('status') as AlertDelivery['status'])
    : ''
  const [error, setErrorFor, errors] = useErrorSlots()
  const beginRequest = useLatestRequest()
  const [creating, setCreating] = useState(false)
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [format, setFormat] = useState('slack')
  const [createError, setCreateError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [pendingDelete, setPendingDelete] = useState<AlertChannel | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [changingUrl, setChangingUrl] = useState<AlertChannel | null>(null)
  const [newUrl, setNewUrl] = useState('')
  const [urlError, setUrlError] = useState<string | null>(null)

  const beginChannelsRequest = useLatestRequest()
  const loadChannels = useCallback(() => {
    const isCurrent = beginChannelsRequest()
    return api
      .listAlertChannels()
      .then((c) => {
        if (!isCurrent()) return
        setChannels(c)
        setErrorFor('channels', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('channels', loadFailed('alert channels', e))
      })
  }, [beginChannelsRequest, setErrorFor])
  useEffect(() => {
    void loadChannels()
  }, [loadChannels])

  const asking = [page, pageSize, sentStatus].join('|')
  const loadDeliveries = useCallback(() => {
    const isCurrent = beginRequest()
    return api
      .listAlertDeliveries({
        limit: pageSize,
        offset: (page - 1) * pageSize,
        status: sentStatus || undefined,
      })
      .then((p) => {
        if (!isCurrent()) return
        setDeliveries(p.items)
        setTotal(p.total)
        setErrorFor('deliveries', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('deliveries', loadFailed('sent alerts', e))
      })
      .finally(() => {
        if (isCurrent()) setAnswered(asking)
      })
  }, [page, pageSize, sentStatus, asking, beginRequest, setErrorFor])
  useEffect(() => {
    void loadDeliveries()
  }, [loadDeliveries])
  // A delivery shown Pending is followed without a reload, and the polling stops once none is.
  // More slowly than a run in flight: a send to a webhook that is down waits out a backoff of
  // up to about an hour, and nothing on the row moves in between.
  usePolling(
    loadDeliveries,
    (deliveries ?? []).some((d) => d.status === 'pending'),
    PENDING_POLL_MS,
  )

  const act = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true)
    try {
      await fn()
      toast.success(done)
      loadChannels()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : 'Action failed')
    } finally {
      setBusy(false)
    }
  }

  // Open until it's done, with a refusal kept in it, as a pipeline delete's.
  const remove = async (c: AlertChannel) => {
    setBusy(true)
    setDeleteError(null)
    try {
      await api.deleteAlertChannel(c.id)
      toast.success(`${c.name} deleted`)
      setPendingDelete(null)
      loadChannels()
    } catch (e) {
      setDeleteError(e instanceof Error ? e.message : 'Delete failed')
    } finally {
      setBusy(false)
    }
  }

  const openCreate = () => {
    setName('')
    setUrl('')
    setFormat('slack')
    setCreateError(null)
    setCreating(true)
  }

  // A failure stays in the dialog with what was typed, like the other dialogs that take input.
  const create = async () => {
    setBusy(true)
    setCreateError(null)
    try {
      await api.createAlertChannel({ name: name.trim(), url: url.trim(), format })
      toast.success(`${name.trim()}: alert channel added`)
      setCreating(false)
      loadChannels()
    } catch (e) {
      setCreateError(e instanceof Error ? e.message : 'Could not add the channel')
    } finally {
      setBusy(false)
    }
  }

  const sendTest = async (c: AlertChannel) => {
    setBusy(true)
    try {
      const r = await api.testAlertChannel(c.id)
      if (r.ok) toast.success(`${c.name}: test alert sent`)
      else toast.error(`${c.name}: ${r.error}`)
      loadDeliveries()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : 'Test failed')
    } finally {
      setBusy(false)
    }
  }

  const saveUrl = async (c: AlertChannel) => {
    setBusy(true)
    setUrlError(null)
    try {
      await api.updateAlertChannel(c.id, { url: newUrl.trim() })
      toast.success(`${c.name}: webhook URL changed`)
      setChangingUrl(null)
      loadChannels()
    } catch (e) {
      setUrlError(e instanceof Error ? e.message : 'Could not change the URL')
    } finally {
      setBusy(false)
    }
  }

  // Each table by its own request: a failed list of sent alerts left the channels table
  // headers with no "Loading…", and the other way round.
  const channelStatus = listStatus(channels, errors.channels ?? null)
  const deliveryStatus = listStatus(deliveries, errors.deliveries ?? null)

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Alerts</h1>
          <span className="subtitle">
            Every channel hears when a pipeline or a job fails for good, recovers, or a pipeline misses its
            SLA, when a job run has waited too long on a person, and when an API key is two weeks from
            expiring.
          </span>
        </div>
      </div>

      {error && <ErrorText>{error}</ErrorText>}

      <div className="list-card">
        <div className="table-filters">
          <div className="list-lead">
            <h2 className="card-title">Channels</h2>
            <RefreshButton what="alert channels" onRefresh={loadChannels} />
          </div>
          <div className="list-actions">
            {can('alerts:create') && (
              <button type="button" className="btn" onClick={openCreate}>
                <PlusIcon />
                New channel
              </button>
            )}
          </div>
        </div>
        <TableScroll>
          <table className="grid">
            <thead>
              <tr>
                <th className="grow">Channel</th>
                <th>Posts to</th>
                <th>Format</th>
                <th>Status</th>
                <th className="actions-cell" />
              </tr>
            </thead>
            <tbody>
              {(channels ?? []).map((c) => (
                <tr key={c.id}>
                  <FullText text={c.name}>
                    <td className="grow">{c.name}</td>
                  </FullText>
                  <td className="mono" data-label="Posts to">
                    <FullText text={c.url_host}>
                      <span className="cap">{c.url_host}</span>
                    </FullText>
                  </td>
                  <td data-label="Format">{FORMATS.find((f) => f.value === c.format)?.label ?? c.format}</td>
                  <td data-label="Status">
                    <span className={c.enabled ? 'pill ok' : 'pill canceled'}>
                      {c.enabled ? 'On' : 'Off'}
                    </span>
                  </td>
                  <td className="actions-cell">
                    <div className="row-actions">
                      {can('alerts:update') && (
                        <>
                          {/* A turned-off channel sends nothing, a test included: the tooltip says so. */}
                          <Tooltip
                            text="Send a test alert"
                            reason={c.enabled ? null : 'Turn the channel on to send a test'}
                          >
                            <button
                              type="button"
                              className="btn-icon act-test"
                              disabled={busy}
                              aria-label={`Send a test alert to ${c.name}`}
                              onClick={() => void sendTest(c)}
                            >
                              <TestIcon />
                            </button>
                          </Tooltip>
                          <Tooltip text={c.enabled ? 'Turn off' : 'Turn on'}>
                            <button
                              type="button"
                              className={c.enabled ? 'btn-icon act-disable' : 'btn-icon act-enable'}
                              disabled={busy}
                              aria-label={`${c.enabled ? 'Turn off' : 'Turn on'} ${c.name}`}
                              onClick={() =>
                                void act(
                                  () => api.updateAlertChannel(c.id, { enabled: !c.enabled }),
                                  `${c.name}: turned ${c.enabled ? 'off' : 'on'}`,
                                )
                              }
                            >
                              {c.enabled ? <DisableIcon /> : <EnableIcon />}
                            </button>
                          </Tooltip>
                          <Tooltip text="Change the webhook URL">
                            <button
                              type="button"
                              className="btn-icon act-edit"
                              disabled={busy}
                              aria-label={`Change the webhook URL of ${c.name}`}
                              onClick={() => {
                                setChangingUrl(c)
                                setNewUrl('')
                                setUrlError(null)
                              }}
                            >
                              <EditIcon />
                            </button>
                          </Tooltip>
                        </>
                      )}
                      {can('alerts:delete') && (
                        <DeleteButton
                          label={`Delete ${c.name}`}
                          title="Delete channel"
                          disabled={busy}
                          onClick={() => {
                            setDeleteError(null)
                            setPendingDelete(c)
                          }}
                        />
                      )}
                    </div>
                  </td>
                </tr>
              ))}
              {channelStatus === 'loading' && <SkeletonRows />}
              {channelStatus === 'empty' && (
                <EmptyRow colSpan={5} title="No alert channels">
                  Until one is added, failures are only visible here and on each pipeline.
                </EmptyRow>
              )}
            </tbody>
          </table>
        </TableScroll>
      </div>

      <div className="list-card">
        <div className="table-filters">
          <div className="list-lead">
            <h2 className="card-title">Sent alerts</h2>
            <RefreshButton what="sent alerts" onRefresh={loadDeliveries} />
          </div>
          <div className="list-actions">
            {/* No visible word: "All statuses" says what it is, and its name is the Select's. */}
            <div className="pager-filter">
              <Select
                ariaLabel="Filter sent alerts by status"
                value={sentStatus}
                placeholder="All statuses"
                options={[
                  { value: '', label: 'All statuses' },
                  { value: 'failed', label: STATUS.failed[1] },
                  { value: 'pending', label: STATUS.pending[1] },
                  { value: 'sent', label: STATUS.sent[1] },
                ]}
                onChange={(v) => list.set({ status: v, page: null })}
              />
            </div>
          </div>
        </div>
        <TableScroll>
          <table className="grid" aria-busy={(deliveries !== null && answered !== asking) || undefined}>
            <thead>
              <tr>
                <th>When</th>
                <th>Event</th>
                <th>Pipeline</th>
                <th>Channel</th>
                <th>Status</th>
                <th className="grow">Message</th>
              </tr>
            </thead>
            <tbody>
              {(deliveries ?? []).map((d) => {
                const [pill, label] = STATUS[d.status]
                return (
                  <tr key={d.id}>
                    <td className="mono">{shortWhen(d.created_at)}</td>
                    <td data-label="Event">{EVENTS[d.event] ?? d.event}</td>
                    <td data-label="Pipeline">
                      {d.pipeline_exists && d.pipeline_id && canPipelines ? (
                        <Link to={`/pipelines/${d.pipeline_id}`} className="link">
                          {d.pipeline_name}
                        </Link>
                      ) : (
                        // Unlinked for a deleted pipeline, or someone who may not see pipelines: its page
                        // would not load.
                        (d.pipeline_name ?? '—')
                      )}
                    </td>
                    <td data-label="Channel">{d.channel_name}</td>
                    <td data-label="Status">
                      <span className={pill}>{label}</span>
                      {d.last_error && (
                        <span className="muted small">
                          {' '}
                          · {d.last_error}
                          {d.status === 'pending' ? `, attempt ${d.attempts}` : ''}
                        </span>
                      )}
                    </td>
                    <td className="grow card-full" data-label="Message">
                      <FullText text={d.text}>
                        <span className="cap">{d.text}</span>
                      </FullText>
                    </td>
                  </tr>
                )
              })}
              {deliveryStatus === 'loading' && <SkeletonRows />}
              {deliveryStatus === 'empty' &&
                (sentStatus ? (
                  <EmptyRow
                    colSpan={6}
                    title="No alerts match this filter"
                    clear={{ label: 'Clear filter', onClick: () => list.set({ status: null, page: null }) }}
                  />
                ) : (
                  <EmptyRow colSpan={6} title="No alerts yet" />
                ))}
            </tbody>
          </table>
        </TableScroll>
        <Pagination
          page={page}
          pageSize={pageSize}
          total={total}
          busy={deliveries !== null && answered !== asking}
          onPage={(n) => list.set({ page: n })}
          // Back to the first page: a deep page can land past the end of the new paging.
          onPageSize={(n) => list.set({ size: n, page: null })}
        />
      </div>

      {creating && (
        <ConfirmDialog
          title="New alert channel"
          confirmLabel="Add channel"
          danger={false}
          asForm
          busy={busy}
          canConfirm={name.trim() !== '' && url.trim() !== ''}
          why={name.trim() === '' ? 'Name the channel.' : 'Enter the webhook URL.'}
          error={createError}
          onConfirm={() => void create()}
          onCancel={() => setCreating(false)}
        >
          <label className="modal-typed">
            <span>
              Name<span aria-hidden="true"> *</span>
            </span>
            <input
              value={name}
              maxLength={100}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. data-oncall"
              required
            />
          </label>
          <label className="modal-typed">
            <span>
              Webhook URL<span aria-hidden="true"> *</span>
            </span>
            {/* A hook URL is a credential: whoever has it can post to the channel. */}
            <input
              type="password"
              aria-describedby="channel-url-help"
              autoComplete="off"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://hooks.slack.com/services/…"
              required
            />
          </label>
          <FieldHelp id="channel-url-help" text="https only. It is stored encrypted and never shown again." />
          <fieldset className="modal-field" aria-describedby="channel-format-help">
            <legend>
              <span className="field-name">Format</span>
            </legend>
            <Segmented
              name="format"
              value={format}
              options={FORMATS.map((f) => ({ value: f.value, label: f.label }))}
              onChange={setFormat}
            />
            <FieldHelp id="channel-format-help" text={FORMATS.find((f) => f.value === format)?.hint ?? ''} />
          </fieldset>
        </ConfirmDialog>
      )}
      {changingUrl && (
        <ConfirmDialog
          title="Change webhook URL"
          body={
            <>
              Alerts for <strong>{changingUrl.name}</strong> will go to the new URL.
            </>
          }
          confirmLabel="Change URL"
          danger={false}
          busy={busy}
          canConfirm={newUrl.trim() !== ''}
          why="Enter the new webhook URL."
          asForm
          error={urlError}
          onConfirm={() => void saveUrl(changingUrl)}
          onCancel={() => setChangingUrl(null)}
        >
          <label className="modal-typed">
            <span>
              New webhook URL<span aria-hidden="true"> *</span>
            </span>
            <input
              type="password"
              autoComplete="off"
              value={newUrl}
              onChange={(e) => setNewUrl(e.target.value)}
              required
            />
          </label>
        </ConfirmDialog>
      )}
      {pendingDelete && (
        <ConfirmDialog
          title="Delete alert channel"
          body={
            <>
              <strong>{pendingDelete.name}</strong> will stop receiving alerts. Alerts already sent stay
              listed.
            </>
          }
          busy={busy}
          error={deleteError}
          onConfirm={() => void remove(pendingDelete)}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  )
}
