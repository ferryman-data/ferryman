import { EditIcon, PlusIcon, RotateIcon } from '../components/ActionIcons'
import { useCallback, useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, type ApiKey, type ApiKeyCreated, type PermissionInfo } from '../api/client'
import { useCan } from '../auth/permissions'
import ConfirmDialog from '../components/ConfirmDialog'
import DeleteButton from '../components/DeleteButton'
import NewKeyDialog from '../components/NewKeyDialog'
import Select from '../components/Select'
import Tooltip, { FullText } from '../components/Tooltip'
import {
  DEFAULT_EXPIRY_DAYS,
  EXPIRY_PRESETS,
  addressesText,
  expiryText,
  parseAddresses,
} from '../lib/apiKeys'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { useLatestRequest } from '../lib/latest'
import { listStatus } from '../lib/listState'
import { groupPermissions } from '../lib/roles'
import { relativeTime, shortWhen } from '../lib/runs'
import { useToast } from '../toast/ToastContext'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import { SkeletonBlock, SkeletonRows } from '../components/Skeleton'
import RefreshButton from '../components/RefreshButton'
import ListFoot from '../components/ListFoot'
import TableScroll from '../components/TableScroll'

export default function ApiKeys() {
  const can = useCan()
  const toast = useToast()
  const [keys, setKeys] = useState<ApiKey[] | null>(null)
  const [error, setErrorFor] = useErrorSlots()
  const [busy, setBusy] = useState(false)
  const [created, setCreated] = useState<ApiKeyCreated | null>(null)
  const [pendingRevoke, setPendingRevoke] = useState<ApiKey | null>(null)
  const [revokeError, setRevokeError] = useState<string | null>(null)
  const [dropped, setDropped] = useState(0)
  const [rotating, setRotating] = useState<ApiKey | null>(null)
  const [rotateDays, setRotateDays] = useState(DEFAULT_EXPIRY_DAYS)
  const [rotateError, setRotateError] = useState<string | null>(null)
  const [limiting, setLimiting] = useState<ApiKey | null>(null)
  const [addresses, setAddresses] = useState('')
  const [limitError, setLimitError] = useState<string | null>(null)
  // A key's details, everything the row has no room for; the permission words load on first open.
  const [viewing, setViewing] = useState<ApiKey | null>(null)
  const [catalog, setCatalog] = useState<PermissionInfo[] | null>(null)
  const [catalogError, setCatalogError] = useState<string | null>(null)
  // In the URL so the user pages can link to "the keys this person made".
  const [params, setParams] = useSearchParams()
  const createdBy = params.get('created_by') ?? ''
  const setCreatedBy = (id: string) => setParams(id ? { created_by: id } : {}, { replace: true })

  const beginRequest = useLatestRequest()
  const load = useCallback(() => {
    const isCurrent = beginRequest()
    return api
      .listApiKeys()
      .then((k) => {
        if (!isCurrent()) return
        setKeys(k)
        setErrorFor('keys', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('keys', loadFailed('API keys', e))
      })
  }, [beginRequest, setErrorFor])
  useEffect(() => {
    void load()
  }, [load])

  const mayCreate = can('api_keys:create')

  const revoke = async (key: ApiKey) => {
    setBusy(true)
    setRevokeError(null)
    try {
      await api.revokeApiKey(key.id)
      toast.success(`${key.name} revoked`)
      setPendingRevoke(null)
      load()
    } catch (e) {
      setRevokeError(e instanceof Error ? e.message : 'Could not revoke the key')
    } finally {
      setBusy(false)
    }
  }

  const openLimit = (key: ApiKey) => {
    setLimiting(key)
    setAddresses(key.allowed_ips.join('\n'))
    setLimitError(null)
  }

  const saveLimit = async (key: ApiKey) => {
    setBusy(true)
    setLimitError(null)
    try {
      await api.updateApiKey(key.id, { allowed_ips: parseAddresses(addresses) })
      toast.success(`${key.name}: allowed addresses saved`)
      setLimiting(null)
      load()
    } catch (e) {
      setLimitError(e instanceof Error ? e.message : 'Could not save the addresses')
    } finally {
      setBusy(false)
    }
  }

  const openDetails = (key: ApiKey) => {
    setViewing(key)
    if (catalog) return
    setCatalogError(null)
    api
      .apiKeyPermissions()
      .then(setCatalog)
      .catch((e) => setCatalogError(loadFailed('the permission names', e)))
  }

  const rotate = async (key: ApiKey) => {
    setBusy(true)
    setRotateError(null)
    try {
      const rotated = await api.rotateApiKey(key.id, { expires_in_days: rotateDays })
      setRotating(null)
      setDropped(key.connection_ids.filter((c) => !rotated.connection_ids.includes(c)).length)
      setCreated(rotated)
      load()
    } catch (e) {
      setRotateError(e instanceof Error ? e.message : 'Could not rotate the key')
    } finally {
      setBusy(false)
    }
  }

  const creators = [
    ...new Map((keys ?? []).filter((k) => k.created_by_id).map((k) => [k.created_by_id!, k.created_by])),
  ]
  const shown = keys && createdBy ? keys.filter((k) => k.created_by_id === createdBy) : keys
  const status = listStatus(shown, error)

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>API keys</h1>
          <span className="subtitle">
            Keys let scripts and CI call the API. Each holds its own permissions and expires.
          </span>
        </div>
      </div>

      {error && <ErrorText>{error}</ErrorText>}

      <div className="list-card">
        {/* The toolbar always: it holds the create button. The creator filter only once there are
            keys to filter. */}
        <div className="table-filters">
          <div className="list-lead">
            <RefreshButton what="API keys" onRefresh={load} />
          </div>
          <div className="list-actions">
            {(keys?.length ?? 0) > 0 && (
              <div className="pager-filter">
                <span>Created by</span>
                <Select
                  ariaLabel="Filter by creator"
                  value={createdBy}
                  options={[
                    { value: '', label: 'Anyone' },
                    ...creators.map(([id, email]) => ({ value: id, label: email })),
                    ...(createdBy && !creators.some(([id]) => id === createdBy)
                      ? [{ value: createdBy, label: 'Someone with no keys' }]
                      : []),
                  ]}
                  onChange={setCreatedBy}
                />
              </div>
            )}
            {mayCreate && (
              <Link to="/admin/api-keys/new" className="btn">
                <PlusIcon />
                New API key
              </Link>
            )}
          </div>
        </div>
        <TableScroll>
          <table className="grid">
            <thead>
              <tr>
                <th className="grow">Name</th>
                {/* Below 1600px these two give way, so a 1280px screen fits the expiry and the actions
                  without scrolling; the name identifies the key, and Created by is also the filter. */}
                <th className="wide-col">Key</th>
                <th className="num">Permissions</th>
                <th>Addresses</th>
                <th className="wide-col">Created by</th>
                <th>Last used</th>
                <th>Expires</th>
                <th className="actions-cell" />
              </tr>
            </thead>
            <tbody>
              {(shown ?? []).map((k) => {
                const ends = expiryText(k)
                return (
                  <tr
                    key={k.id}
                    className="clickable"
                    onClick={(e) => {
                      // A click on the name opens the details by itself; the row must not open them again.
                      if (!(e.target as HTMLElement).closest('button')) openDetails(k)
                    }}
                  >
                    <FullText text={k.name}>
                      <td className="grow">
                        <button
                          type="button"
                          className="link"
                          aria-haspopup="dialog"
                          onClick={() => openDetails(k)}
                        >
                          {k.name}
                        </button>
                      </td>
                    </FullText>
                    <td className="mono wide-col" data-label="Key">
                      {k.prefix}…
                    </td>
                    <td className="num" data-label="Permissions">
                      {k.permissions.length}
                    </td>
                    <td data-label="Addresses">
                      <span className="cap mono">{addressesText(k.allowed_ips)}</span>
                    </td>
                    <td className="wide-col" data-label="Created by">
                      <FullText text={k.created_by}>
                        <span className="cap">{k.created_by}</span>
                      </FullText>
                    </td>
                    <td data-label="Last used">{k.last_used_at ? relativeTime(k.last_used_at) : 'Never'}</td>
                    <td data-label="Expires">
                      {ends.tone === 'ok' ? (
                        ends.text
                      ) : (
                        <span className={ends.tone === 'expired' ? 'pill fail' : 'pill warn'}>
                          {ends.text}
                        </span>
                      )}
                    </td>
                    <td className="actions-cell" onClick={(e) => e.stopPropagation()}>
                      <div className="row-actions">
                        {mayCreate && (
                          <Tooltip text="Edit the addresses it may be used from">
                            <button
                              type="button"
                              className="btn-icon act-edit"
                              disabled={busy}
                              aria-label={`Edit addresses for ${k.name}`}
                              onClick={() => openLimit(k)}
                            >
                              <EditIcon />
                            </button>
                          </Tooltip>
                        )}
                        {mayCreate && (
                          <Tooltip text="Rotate: new secret, new expiry, same key">
                            <button
                              type="button"
                              className="btn-icon act-restart"
                              disabled={busy}
                              aria-label={`Rotate ${k.name}`}
                              onClick={() => {
                                setRotating(k)
                                setRotateDays(DEFAULT_EXPIRY_DAYS)
                                setRotateError(null)
                              }}
                            >
                              <RotateIcon />
                            </button>
                          </Tooltip>
                        )}
                        {can('api_keys:revoke') && (
                          <DeleteButton
                            label={`Revoke ${k.name}`}
                            title="Revoke key"
                            disabled={busy}
                            onClick={() => {
                              setRevokeError(null)
                              setPendingRevoke(k)
                            }}
                          />
                        )}
                      </div>
                    </td>
                  </tr>
                )
              })}
              {status === 'loading' && <SkeletonRows />}
              {status === 'empty' && createdBy && (
                <EmptyRow
                  colSpan={8}
                  title="No working or expired keys were made by this person"
                  clear={{ label: 'Show all', onClick: () => setCreatedBy('') }}
                />
              )}
              {status === 'empty' && !createdBy && (
                <EmptyRow colSpan={8} title="No API keys">
                  Create one to call the API from a script or CI job.
                </EmptyRow>
              )}
            </tbody>
          </table>
        </TableScroll>
        <ListFoot shown={shown?.length ?? 0} total={keys?.length ?? null} noun={['API key', 'API keys']} />
      </div>

      {viewing && (
        <ConfirmDialog title={viewing.name} info onCancel={() => setViewing(null)}>
          <KeyDetails apiKey={viewing} catalog={catalog} catalogError={catalogError} />
        </ConfirmDialog>
      )}
      {created && <NewKeyDialog created={created} dropped={dropped} onDone={() => setCreated(null)} />}
      {limiting && (
        <ConfirmDialog
          title="Allowed addresses"
          body={
            <>
              Where <strong>{limiting.name}</strong> may be used from. A request from anywhere else gets 403.
            </>
          }
          confirmLabel="Save addresses"
          danger={false}
          asForm
          busy={busy}
          error={limitError}
          onConfirm={() => void saveLimit(limiting)}
          onCancel={() => setLimiting(null)}
        >
          <label className="modal-typed">
            <span>Addresses and ranges</span>
            <textarea
              className="mono"
              rows={4}
              value={addresses}
              onChange={(e) => setAddresses(e.target.value)}
              placeholder="203.0.113.0/24"
              spellCheck={false}
            />
          </label>
          <p className="muted small">One per line. Empty, the key works from any address.</p>
        </ConfirmDialog>
      )}
      {rotating && (
        <ConfirmDialog
          title="Rotate API key"
          body={
            <>
              <strong>{rotating.name}</strong> keeps its name and permissions and gets a new secret. The
              current secret stops working at once: update everything that uses it.
              {rotating.connection_ids.length > 0 &&
                " A restricted connection you can't use is taken off its list."}
            </>
          }
          confirmLabel="Rotate key"
          busy={busy}
          error={rotateError}
          onConfirm={() => void rotate(rotating)}
          onCancel={() => setRotating(null)}
        >
          <fieldset className="modal-field">
            <legend>
              <span className="field-name">New expiry</span>
            </legend>
            <div className="radio-row">
              {EXPIRY_PRESETS.map((d) => (
                <label key={d} className="radio-inline">
                  <input
                    type="radio"
                    name="rotate-expiry"
                    checked={rotateDays === d}
                    onChange={() => setRotateDays(d)}
                  />
                  {d} days
                </label>
              ))}
            </div>
          </fieldset>
        </ConfirmDialog>
      )}
      {pendingRevoke && (
        <ConfirmDialog
          title="Revoke API key"
          body={
            <>
              <strong>{pendingRevoke.name}</strong> stops working at once: anything using it gets 401. This
              can't be undone.
            </>
          }
          confirmLabel="Revoke"
          busy={busy}
          error={revokeError}
          onConfirm={() => void revoke(pendingRevoke)}
          onCancel={() => setPendingRevoke(null)}
        />
      )}
    </div>
  )
}

function KeyDetails({
  apiKey: k,
  catalog,
  catalogError,
}: {
  apiKey: ApiKey
  catalog: PermissionInfo[] | null
  catalogError: string | null
}) {
  const held = catalog?.filter((c) => k.permissions.includes(c.permission)) ?? []
  return (
    <>
      <dl className="kv">
        <div>
          <dt>Key</dt>
          <dd className="mono">{k.prefix}…</dd>
        </div>
        <div>
          <dt>Addresses</dt>
          <dd className="mono">
            {k.allowed_ips.length === 0
              ? 'Any address'
              : k.allowed_ips.map((ip) => (
                  <span key={ip} className="kv-line">
                    {ip}
                  </span>
                ))}
          </dd>
        </div>
        <div>
          <dt>Created by</dt>
          <dd>
            {k.created_by}, {shortWhen(k.created_at)}
          </dd>
        </div>
        <div>
          <dt>Last used</dt>
          <dd>{k.last_used_at ? shortWhen(k.last_used_at) : 'Never'}</dd>
        </div>
        <div>
          <dt>Expires</dt>
          <dd>
            {shortWhen(k.expires_at)} ({expiryText(k).text.toLowerCase()})
          </dd>
        </div>
      </dl>
      <h3 className="kv-heading">Permissions</h3>
      {catalogError ? (
        <ErrorText>{catalogError}</ErrorText>
      ) : !catalog ? (
        <SkeletonBlock />
      ) : (
        <dl className="kv">
          {groupPermissions(held).map((g) => (
            <div key={g.label}>
              <dt>{g.label}</dt>
              <dd>{g.items.map((i) => i.description).join(', ')}</dd>
            </div>
          ))}
        </dl>
      )}
    </>
  )
}
