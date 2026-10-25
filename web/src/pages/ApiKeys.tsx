import { useCallback, useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api, type ApiKey, type ApiKeyCreated, type Connection, type PermissionInfo } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useCan } from '../auth/permissions'
import ConfirmDialog from '../components/ConfirmDialog'
import DeleteButton from '../components/DeleteButton'
import Select from '../components/Select'
import { DEFAULT_EXPIRY_DAYS, EXPIRY_PRESETS, MAX_EXPIRY_DAYS, expiryText } from '../lib/apiKeys'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { listStatus } from '../lib/listState'
import { groupPermissions, withImplied, withoutDependents } from '../lib/roles'
import { relativeTime, shortWhen } from '../lib/runs'
import { useToast } from '../toast/ToastContext'

const CUSTOM = 'custom'

export default function ApiKeys() {
  const can = useCan()
  const toast = useToast()
  const { user: me } = useAuth()
  const mine = me?.permissions ?? []
  const [keys, setKeys] = useState<ApiKey[] | null>(null)
  const [catalog, setCatalog] = useState<PermissionInfo[]>([])
  const [error, setErrorFor] = useErrorSlots()
  const [creating, setCreating] = useState(false)
  const [name, setName] = useState('')
  const [perms, setPerms] = useState<Set<string>>(new Set())
  const [expiry, setExpiry] = useState<number | typeof CUSTOM>(DEFAULT_EXPIRY_DAYS)
  const [customDays, setCustomDays] = useState('')
  const [formError, setFormError] = useState<string | null>(null)
  // Restricted connections the maker may use, which a key must list to use; others need no listing.
  const [restricted, setRestricted] = useState<Connection[]>([])
  const [connIds, setConnIds] = useState<Set<string>>(new Set())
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
  useEffect(() => {
    if (!mayCreate) return
    api
      .apiKeyPermissions()
      .then((c) => {
        setCatalog(c)
        setErrorFor('catalog', null)
      })
      .catch((e) => setErrorFor('catalog', loadFailed('the permissions a key may hold', e)))
  }, [mayCreate, setErrorFor])

  const mayListConnections = mayCreate && can('connections:view')
  useEffect(() => {
    if (!mayListConnections) return
    api
      .listConnections()
      .then((all) => setRestricted(all.filter((c) => c.access_roles !== null && c.usable)))
      .catch((e) => setErrorFor('connections', loadFailed('connections', e)))
  }, [mayListConnections, setErrorFor])

  const days = expiry === CUSTOM ? Number(customDays) : expiry
  const daysValid = Number.isInteger(days) && days >= 1 && days <= MAX_EXPIRY_DAYS
  const why = !name.trim()
    ? 'Name the key.'
    : perms.size === 0
      ? 'Give the key at least one permission.'
      : !daysValid
        ? `Expiry must be 1 to ${MAX_EXPIRY_DAYS} days.`
        : null

  const toggle = (permission: string) =>
    setPerms((p) =>
      p.has(permission) ? withoutDependents(p, permission, catalog) : withImplied(p, permission, catalog),
    )

  const reset = () => {
    setCreating(false)
    setName('')
    setPerms(new Set())
    setExpiry(DEFAULT_EXPIRY_DAYS)
    setCustomDays('')
    setConnIds(new Set())
    setFormError(null)
  }

  const create = async () => {
    setBusy(true)
    setFormError(null)
    try {
      const key = await api.createApiKey({
        name: name.trim(),
        permissions: [...perms],
        expires_in_days: days,
        connection_ids: [...connIds],
      })
      reset()
      setCreated(key)
      load()
    } catch (e) {
      setFormError(e instanceof Error ? e.message : 'Could not create the key')
    } finally {
      setBusy(false)
    }
  }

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

  const copy = async (token: string) => {
    try {
      await navigator.clipboard.writeText(token)
      toast.success('Key copied')
    } catch {
      toast.error('Could not copy; select the key and copy it')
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
        {!creating && mayCreate && <button onClick={() => setCreating(true)}>+ New key</button>}
      </div>

      {error && <p className="error">{error}</p>}

      {creating && (
        <form
          className="card form roles-editor"
          noValidate
          onSubmit={(e) => {
            e.preventDefault()
            if (!busy && !why) void create()
          }}
        >
          <h2>New API key</h2>
          {formError && <p className="error">{formError}</p>}
          <label>
            Name
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. ci-deploy"
              maxLength={100}
              required
            />
          </label>
          <fieldset className="enum-field">
            <legend>
              <span className="field-name">Expires after</span>
            </legend>
            <div className="radio-row">
              {EXPIRY_PRESETS.map((d) => (
                <label key={d} className="radio-inline">
                  <input type="radio" name="expiry" checked={expiry === d} onChange={() => setExpiry(d)} />
                  {d} days
                </label>
              ))}
              <label className="radio-inline">
                <input
                  type="radio"
                  name="expiry"
                  checked={expiry === CUSTOM}
                  onChange={() => setExpiry(CUSTOM)}
                />
                Custom
              </label>
            </div>
            {expiry === CUSTOM && (
              <label>
                Days
                <input
                  type="number"
                  min={1}
                  max={MAX_EXPIRY_DAYS}
                  value={customDays}
                  onChange={(e) => setCustomDays(e.target.value)}
                />
              </label>
            )}
            <span className="muted small">
              At most a year. Alert channels hear two weeks before a key expires; then it stops working.
            </span>
          </fieldset>
          <div className="perm-groups">
            {groupPermissions(catalog).map((group) => (
              <fieldset key={group.label} className="perm-group">
                <legend>{group.label}</legend>
                {group.items.map((item) => (
                  <label key={item.permission} className="perm">
                    <input
                      type="checkbox"
                      aria-label={item.description}
                      checked={perms.has(item.permission)}
                      disabled={!mine.includes(item.permission)}
                      title={
                        mine.includes(item.permission)
                          ? undefined
                          : "You don't hold this permission, so you can't grant it"
                      }
                      onChange={() => toggle(item.permission)}
                    />
                    <span>{item.description}</span>
                  </label>
                ))}
              </fieldset>
            ))}
          </div>
          <span className="muted small">
            A key can never manage users, roles or other keys. Its permissions can't be changed later.
          </span>
          {restricted.length > 0 && (
            <fieldset className="perm-group">
              <legend>Restricted connections</legend>
              <span className="muted small">
                A key has no role, so it uses a restricted connection only if it is ticked here. Other
                connections need no ticking.
              </span>
              {restricted.map((c) => (
                <label key={c.id} className="perm">
                  <input
                    type="checkbox"
                    checked={connIds.has(c.id)}
                    onChange={(e) =>
                      setConnIds((current) => {
                        const next = new Set(current)
                        if (e.target.checked) next.add(c.id)
                        else next.delete(c.id)
                        return next
                      })
                    }
                  />
                  <span>{c.name}</span>
                </label>
              ))}
            </fieldset>
          )}
          <div className="actions">
            <button type="submit" disabled={busy || Boolean(why)} aria-describedby="key-why">
              {busy ? 'Creating…' : 'Create key'}
            </button>
            <button type="button" className="link" onClick={reset}>
              Cancel
            </button>
            {why && (
              <span id="key-why" className="muted small">
                {why}
              </span>
            )}
          </div>
        </form>
      )}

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

      {created && (
        <ConfirmDialog
          title="Copy your new API key"
          body={
            <>
              This is the only time the key for <strong>{created.name}</strong> is shown. Store it in your
              CI's secret store; it can't be shown again.
            </>
          }
          confirmLabel="Done"
          danger={false}
          dismissible={false}
          onConfirm={() => setCreated(null)}
          onCancel={() => setCreated(null)}
        >
          <div className="token-row">
            <input
              className="mono"
              readOnly
              aria-label="New API key"
              value={created.token}
              onFocus={(e) => e.target.select()}
            />
            <button type="button" className="btn-ghost" onClick={() => void copy(created.token)}>
              Copy
            </button>
          </div>
          <span className="muted small">
            Send it as <code>Authorization: Bearer &lt;key&gt;</code>.
          </span>
        </ConfirmDialog>
      )}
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
