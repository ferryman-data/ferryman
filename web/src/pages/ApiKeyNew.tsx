import { useEffect, useId, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type ApiKeyCreated, type Connection, type PermissionInfo } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useCan } from '../auth/permissions'
import Breadcrumb from '../components/Breadcrumb'
import NewKeyDialog from '../components/NewKeyDialog'
import PermissionGrid from '../components/PermissionGrid'
import { DEFAULT_EXPIRY_DAYS, EXPIRY_PRESETS, MAX_EXPIRY_DAYS, parseAddresses } from '../lib/apiKeys'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { CANT_GRANT_NOTE } from '../lib/roles'
import ErrorText from '../components/ErrorText'
import FormSkeleton from '../components/FormSkeleton'
import BusyLabel from '../components/BusyLabel'

const CUSTOM = 'custom'

export default function ApiKeyNew() {
  const can = useCan()
  const navigate = useNavigate()
  const { user: me } = useAuth()
  const mine = me?.permissions ?? []
  const noteId = useId()
  const [catalog, setCatalog] = useState<PermissionInfo[] | null>(null)
  const [error, setErrorFor, errors] = useErrorSlots()
  const [name, setName] = useState('')
  const [perms, setPerms] = useState<Set<string>>(new Set())
  const [expiry, setExpiry] = useState<number | typeof CUSTOM>(DEFAULT_EXPIRY_DAYS)
  const [customDays, setCustomDays] = useState('')
  const [formError, setFormError] = useState<string | null>(null)
  // Restricted connections the maker may use, which a key must list to use; others need no listing.
  const [restricted, setRestricted] = useState<Connection[]>([])
  const [connIds, setConnIds] = useState<Set<string>>(new Set())
  const [addresses, setAddresses] = useState('')
  const [busy, setBusy] = useState(false)
  const [created, setCreated] = useState<ApiKeyCreated | null>(null)

  useEffect(() => {
    api
      .apiKeyPermissions()
      .then(setCatalog)
      .catch((e) => setErrorFor('catalog', loadFailed('the permissions a key may hold', e)))
  }, [setErrorFor])

  const mayListConnections = can('connections:view')
  useEffect(() => {
    if (!mayListConnections) return
    api
      .listConnections()
      .then((all) => setRestricted(all.filter((c) => c.access_teams !== null && c.usable)))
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

  const create = async () => {
    setBusy(true)
    setFormError(null)
    try {
      setCreated(
        await api.createApiKey({
          name: name.trim(),
          permissions: [...perms],
          expires_in_days: days,
          connection_ids: [...connIds],
          allowed_ips: parseAddresses(addresses),
        }),
      )
    } catch (e) {
      setFormError(e instanceof Error ? e.message : 'Could not create the key')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb trail={[{ label: 'API keys', to: '/admin/api-keys' }, { label: 'New API key' }]} />
        </div>
      </div>
      {error && <ErrorText>{error}</ErrorText>}
      {/* Not before the permission list: the grid showed no boxes, and stayed empty under an error. */}
      {errors.catalog ? null : !catalog ? (
        <FormSkeleton
          className="card form roles-editor"
          fields={2}
          groups={6}
          label="Loading the permissions…"
        />
      ) : (
        <form
          className="card form roles-editor"
          noValidate
          onSubmit={(e) => {
            e.preventDefault()
            if (!busy && !why) void create()
          }}
        >
          {formError && <ErrorText>{formError}</ErrorText>}
          <label>
            <span>
              Name<span aria-hidden="true"> *</span>
            </span>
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
          {catalog.some((c) => !mine.includes(c.permission)) && (
            <span id={noteId} className="muted small">
              {CANT_GRANT_NOTE}
            </span>
          )}
          <PermissionGrid catalog={catalog} perms={perms} onChange={setPerms} mine={mine} noteId={noteId} />
          <span className="muted small">
            A key can never manage users, roles, teams or other keys. Its permissions can't be changed later.
          </span>
          {restricted.length > 0 && (
            <fieldset className="perm-group">
              <legend>Restricted connections</legend>
              <span className="muted small">
                A key is in no team, so it uses a restricted connection only if it is ticked here. Other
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
          <label>
            Allowed addresses
            <textarea
              className="mono"
              rows={3}
              value={addresses}
              onChange={(e) => setAddresses(e.target.value)}
              placeholder="203.0.113.0/24"
              spellCheck={false}
            />
          </label>
          <span className="muted small">
            One address or range per line. Empty, the key works from any address. You can change this later.
          </span>
          <div className="actions">
            <button
              type="submit"
              disabled={busy || Boolean(why)}
              aria-describedby={why ? 'key-why' : undefined}
            >
              <BusyLabel busy={busy} doing="Creating…">
                Create key
              </BusyLabel>
            </button>
            <button type="button" className="link" onClick={() => navigate('/admin/api-keys')}>
              Cancel
            </button>
          </div>
          {why && (
            <p id="key-why" className="muted small wizard-why">
              {why}
            </p>
          )}
        </form>
      )}
      {created && <NewKeyDialog created={created} onDone={() => navigate('/admin/api-keys')} />}
    </div>
  )
}
