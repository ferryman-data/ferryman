import { useCallback, useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, type ApiKey, type ApiKeyCreated } from '../api/client'
import { useCan } from '../auth/permissions'
import ConfirmDialog from '../components/ConfirmDialog'
import DeleteButton from '../components/DeleteButton'
import NewKeyDialog from '../components/NewKeyDialog'
import Select from '../components/Select'
import { DEFAULT_EXPIRY_DAYS, EXPIRY_PRESETS, expiryText } from '../lib/apiKeys'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { listStatus } from '../lib/listState'
import { relativeTime, shortWhen } from '../lib/runs'
import { useToast } from '../toast/ToastContext'

export default function ApiKeys() {
  const can = useCan()
  const toast = useToast()
  const [keys, setKeys] = useState<ApiKey[] | null>(null)
  const [error, setErrorFor] = useErrorSlots()
  const [busy, setBusy] = useState(false)
  const [created, setCreated] = useState<ApiKeyCreated | null>(null)
  const [pendingRevoke, setPendingRevoke] = useState<ApiKey | null>(null)
  const [rotating, setRotating] = useState<ApiKey | null>(null)
  const [rotateDays, setRotateDays] = useState(DEFAULT_EXPIRY_DAYS)
  const [rotateError, setRotateError] = useState<string | null>(null)
  // In the URL so the user pages can link to "the keys this person made".
  const [params, setParams] = useSearchParams()
  const createdBy = params.get('created_by') ?? ''
  const setCreatedBy = (id: string) => setParams(id ? { created_by: id } : {}, { replace: true })

  const load = useCallback(() => {
    api
      .listApiKeys()
      .then((k) => {
        setKeys(k)
        setErrorFor('keys', null)
      })
      .catch((e) => setErrorFor('keys', loadFailed('API keys', e)))
  }, [setErrorFor])
  useEffect(load, [load])

  const mayCreate = can('api_keys:create')

  const revoke = async (key: ApiKey) => {
    setBusy(true)
    try {
      await api.revokeApiKey(key.id)
      toast.success(`${key.name} revoked`)
      setPendingRevoke(null)
      load()
    } catch (e) {
      toast.error(e instanceof Error ? e.message : 'Could not revoke the key')
    } finally {
      setBusy(false)
    }
  }

  const rotate = async (key: ApiKey) => {
    setBusy(true)
    setRotateError(null)
    try {
      const rotated = await api.rotateApiKey(key.id, { expires_in_days: rotateDays })
      setRotating(null)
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
  const shown = createdBy ? (keys ?? []).filter((k) => k.created_by_id === createdBy) : keys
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
        {mayCreate && (
          <Link to="/admin/api-keys/new" className="btn">
            + New key
          </Link>
        )}
      </div>

      {error && <p className="error">{error}</p>}

      {(keys?.length ?? 0) > 0 && (
        <div className="table-filters">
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
        </div>
      )}
      <div className="table-scroll">
        <table className="grid">
          <thead>
            <tr>
              <th className="grow">Name</th>
              <th>Key</th>
              <th className="num">Permissions</th>
              <th className="opt-col">Created by</th>
              <th>Last used</th>
              <th>Expires</th>
              <th className="actions-cell" />
            </tr>
          </thead>
          <tbody>
            {(shown ?? []).map((k) => {
              const ends = expiryText(k)
              return (
                <tr key={k.id}>
                  <td className="grow" title={k.name}>
                    {k.name}
                  </td>
                  <td className="mono" data-label="Key">
                    {k.prefix}…
                  </td>
                  <td className="num" data-label="Permissions" title={k.permissions.join(', ')}>
                    {k.permissions.length}
                  </td>
                  <td className="opt-col" data-label="Created by">
                    <span className="cap" title={`${k.created_by}, ${shortWhen(k.created_at)}`}>
                      {k.created_by}
                    </span>
                  </td>
                  <td data-label="Last used" title={k.last_used_at ?? undefined}>
                    {k.last_used_at ? relativeTime(k.last_used_at) : 'Never'}
                  </td>
                  <td data-label="Expires" title={shortWhen(k.expires_at)}>
                    {ends.tone === 'ok' ? (
                      ends.text
                    ) : (
                      <span className={ends.tone === 'expired' ? 'pill fail' : 'pill warn'}>{ends.text}</span>
                    )}
                  </td>
                  <td className="actions-cell">
                    <div className="row-actions">
                      {mayCreate && (
                        <button
                          className="btn-ghost"
                          disabled={busy}
                          aria-label={`Rotate ${k.name}`}
                          title="New secret, new expiry, same key"
                          onClick={() => {
                            setRotating(k)
                            setRotateDays(DEFAULT_EXPIRY_DAYS)
                            setRotateError(null)
                          }}
                        >
                          Rotate
                        </button>
                      )}
                      {can('api_keys:revoke') && (
                        <DeleteButton
                          label={`Revoke ${k.name}`}
                          title="Revoke key"
                          disabled={busy}
                          onClick={() => setPendingRevoke(k)}
                        />
                      )}
                    </div>
                  </td>
                </tr>
              )
            })}
            {status === 'loading' && (
              <tr>
                <td colSpan={7} className="muted">
                  Loading…
                </td>
              </tr>
            )}
            {status === 'empty' && createdBy && (
              <tr>
                <td colSpan={7} className="muted">
                  No working or expired keys were made by this person ·{' '}
                  <button type="button" className="link" onClick={() => setCreatedBy('')}>
                    Show all
                  </button>
                </td>
              </tr>
            )}
            {status === 'empty' && !createdBy && (
              <tr>
                <td colSpan={7} className="empty">
                  <span className="empty-t">No API keys</span>
                  <span className="muted small">Create one to call the API from a script or CI job.</span>
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {created && <NewKeyDialog created={created} onDone={() => setCreated(null)} />}
      {rotating && (
        <ConfirmDialog
          title="Rotate API key"
          body={
            <>
              <strong>{rotating.name}</strong> keeps its name and permissions and gets a new secret. The
              current secret stops working at once: update everything that uses it.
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
          onConfirm={() => void revoke(pendingRevoke)}
          onCancel={() => setPendingRevoke(null)}
        />
      )}
    </div>
  )
}
