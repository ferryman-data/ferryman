import { useEffect, useId, useMemo, useRef, useState, type FormEvent } from 'react'
import {
  api,
  type AccessTeam,
  type Connection,
  type ConnectionCredential,
  type ConnectionRole,
  type ConnectionSecretStore,
  type ConnectionChange,
  type ConnectionUpdated,
  type RestartedPipeline,
  type ConnectorCatalogEntry,
  type JsonSchemaProp,
} from '../api/client'
import { PROVIDER_NAMES } from '../lib/cloud'
import { MAX_CONCURRENT_RUNS } from '../lib/runs'
import { givenOut, SECRET_NAME } from '../lib/secretStores'
import ConnectionCheckDialog from './ConnectionCheckDialog'
import ConnectorIcon from './ConnectorIcon'
import FieldHelp from './FieldHelp'
import Segmented, { SEGMENTED_MAX } from './Segmented'
import Select from './Select'
import { NO_TEAMS } from '../lib/teams'
import ErrorText from './ErrorText'
import BusyLabel from './BusyLabel'

// The schema's title, else the key: "connection_string" -> "Connection string".
const labelText = (key: string, prop?: JsonSchemaProp) => {
  if (prop?.title) return prop.title
  const words = key.replace(/_/g, ' ')
  return words.charAt(0).toUpperCase() + words.slice(1)
}

const isCredential = (prop: JsonSchemaProp) => Boolean(prop['x-secret']) || prop['x-group'] === 'credentials'

const ROLE_LABELS: Record<Role, string> = { source: 'Source', destination: 'Destination', both: 'Both' }

const isKeptSecret = (v: unknown): v is string => typeof v === 'string' && v.startsWith('kv:')

// What each role is for, under its name on the role card.
const ROLE_HINTS: Record<Role, string> = {
  source: 'Pipelines read from it.',
  destination: 'Pipelines write to it.',
  both: 'Pipelines read from it and write to it.',
}

// The form's one choice, and the roles a connection stores for it.
const ROLES: Role[] = ['source', 'destination', 'both']
const ROLES_OF: Record<Role, ConnectionRole[]> = {
  source: ['source'],
  destination: ['destination'],
  both: ['source', 'destination'],
}
const roleOf = (roles: ConnectionRole[]): Role => (roles.length > 1 ? 'both' : roles[0])

interface Props {
  catalog: ConnectorCatalogEntry[]
  // An edit hands on what the server did besides saving: pipelines it restarted, warnings.
  onCreated: (saved?: ConnectionUpdated) => void
  onCancel: () => void
  existing?: Connection
}

// 'both': a connection pipelines read from and write to, for a connector that is both (the
// catalog's 'both' entry, whose schema takes each role's settings).
type Role = ConnectionRole | 'both'
type SignIn = 'password' | 'cloud'
// A secret setting read from a secret store: which store, and the secret's name there.
interface FromStore {
  store: string
  secret: string
}
// The reference a connection keeps for it, which the server checks and resolves at each connect.
const storeRef = (from: FromStore) => `store:${from.store.replaceAll('-', '')}/${from.secret.trim()}`

// Past this many choices a row of radios wraps into a block (a connector's SSL mode has seven
// with Default): they are listed in a select instead.
const RADIO_MAX = 5

function inputType(prop: JsonSchemaProp): string {
  if (prop['x-secret']) return 'password'
  if (prop.type === 'integer' || prop.type === 'number') return 'number'
  return 'text'
}

export default function ConnectionForm({ catalog, onCreated, onCancel, existing }: Props) {
  const editing = Boolean(existing)
  // False once the form is gone (Cancel navigates away): a dry run answering after that saves nothing.
  // Set in the effect as well as cleared: StrictMode runs setup, cleanup, then setup again.
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  // What a dry run said this edit restarts, waiting for confirmation; null when nothing is asked.
  // What Save has built and is checking before it is saved (#288): the body as the save sends it,
  // and for an edit the pipelines its dry run said it restarts. The check dialog stands between
  // the form and the save, and saves exactly this, whatever the fields say since.
  const [checking, setChecking] = useState<{
    body: ConnectionChange
    restarted: RestartedPipeline[]
  } | null>(null)
  const [pickerOpen, setPickerOpen] = useState(!existing)
  const [filter, setFilter] = useState('')
  const [role, setRole] = useState<Role>('source')
  const forRole = useMemo(() => catalog.filter((c) => c.role === role), [catalog, role])
  // Only the roles some connector has.
  const offeredRoles = ROLES.filter((r) => catalog.some((c) => c.role === r))
  const [connector, setConnector] = useState('')
  const [name, setName] = useState('')
  const [config, setConfig] = useState<Record<string, string>>({})
  const [initialConfig, setInitialConfig] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [initDone, setInitDone] = useState(false)
  // Who may use the connection's credentials: everyone with connections:use (null), or admins
  // and the teams ticked.
  const [restricted, setRestricted] = useState(existing?.access_teams != null)
  const [accessTeams, setAccessTeams] = useState<string[]>(existing?.access_teams ?? [])
  // The limit on runs at once, as typed: empty is no limit.
  const [runLimit, setRunLimit] = useState(
    existing?.max_concurrent_runs != null ? String(existing.max_concurrent_runs) : '',
  )
  // Text the browser could not read as a number: a number field hands that over as empty, which
  // would otherwise save as no limit while the field still shows what was typed.
  const [runLimitUnread, setRunLimitUnread] = useState(false)
  const runLimitHintId = useId()
  const runLimitErrorId = useId()
  const [teamOptions, setTeamOptions] = useState<AccessTeam[] | null>(null)
  const [teamOptionsError, setTeamOptionsError] = useState<string | null>(null)
  // A password, or one of the organization's cloud credentials, for a connector that can take
  // one. Only a choice the user made is state; otherwise it is what the connection has.
  const [signInEdit, setSignInEdit] = useState<SignIn | null>(null)
  const [credentialEdit, setCredentialEdit] = useState<string | null>(null)
  const [credentials, setCredentials] = useState<ConnectionCredential[] | null>(null)
  const [credentialsError, setCredentialsError] = useState<string | null>(null)
  // The secret stores the user may name a secret in, and each secret setting's own choice once
  // the user made one: a store and a name, or null for a value typed here.
  const [stores, setStores] = useState<ConnectionSecretStore[] | null>(null)
  const [storesError, setStoresError] = useState<string | null>(null)
  const [fromStoreEdit, setFromStoreEdit] = useState<Record<string, FromStore | null>>({})

  useEffect(() => {
    let live = true
    api
      .accessTeams()
      .then((options) => live && setTeamOptions(options))
      .catch((e) => live && setTeamOptionsError(e instanceof Error ? e.message : 'Could not load teams'))
    return () => {
      live = false
    }
  }, [])

  const selected = forRole.find((c) => c.name === connector)
  // The roles the chosen connector has: what the edit form can switch between.
  const connectorRoles = ROLES.filter((r) => catalog.some((c) => c.role === r && c.name === connector))
  const props = selected?.config_schema.properties ?? {}
  const clouds = selected?.cloud_sign_in ?? []
  const offersCloud = clouds.length > 0
  const signIn: SignIn = offersCloud
    ? (signInEdit ?? (existing?.cloud_credential ? 'cloud' : 'password'))
    : 'password'
  const byCloud = signIn === 'cloud'
  // What a credential's sign-in takes the place of: hidden and never sent with one, and those that
  // aren't secrets (Azure SQL's user) required without, which the schema can't say on its own.
  const replaced = offersCloud ? (selected?.cloud_replaces ?? []) : []
  const hidden = (k: string) => byCloud && replaced.includes(k)
  // The other way to sign in, named by its secret: a password, or Blob Storage's SAS token.
  const ownSecret = replaced.find((k) => props[k]?.['x-secret'])
  const ownSignIn = ownSecret ? labelText(ownSecret, props[ownSecret]) : 'Password'
  const required = [
    ...(selected?.config_schema.required ?? []),
    ...(byCloud ? [] : replaced.filter((k) => props[k] && !props[k]['x-secret'])),
  ]
  const credentialId = credentialEdit ?? existing?.cloud_credential?.id ?? ''
  const hasSecret = Object.values(props).some((p) => p['x-secret'])

  useEffect(() => {
    if (!hasSecret) return
    let live = true
    api
      .connectionSecretStores()
      .then((list) => live && setStores(list))
      .catch((e) => live && setStoresError(e instanceof Error ? e.message : 'Could not load secret stores'))
    return () => {
      live = false
    }
  }, [hasSecret])
  // Where a secret setting's value comes from: what the user chose, else what the connection has.
  const savedInStore = (k: string): FromStore | null => {
    const saved = existing?.store_secrets?.find((s) => s.setting === k)
    return saved ? { store: saved.store_id, secret: saved.secret } : null
  }
  const fromStore = (k: string): FromStore | null =>
    Object.hasOwn(fromStoreEdit, k) ? fromStoreEdit[k] : savedInStore(k)
  // The stores a setting can choose: the user's, and the one it reads from now though the user
  // may not name a secret there: keeping it is allowed.
  const storeOptions = (k: string) => {
    const saved = existing?.store_secrets?.find((s) => s.setting === k)
    return [
      ...(stores ?? []).map((s) => ({ value: s.id, label: s.name })),
      ...(saved && !stores?.some((s) => s.id === saved.store_id)
        ? [{ value: saved.store_id, label: saved.store_name ?? 'A deleted secret store' }]
        : []),
    ]
  }
  const offersStores = (k: string) => (stores?.length ?? 0) > 0 || savedInStore(k) !== null

  useEffect(() => {
    if (!offersCloud) return
    let live = true
    api
      .connectionCloudCredentials()
      .then((list) => live && setCredentials(list))
      .catch(
        (e) =>
          live && setCredentialsError(e instanceof Error ? e.message : 'Could not load cloud credentials'),
      )
    return () => {
      live = false
    }
  }, [offersCloud])
  // The ones of a cloud this connector signs in to, and the connection's own even when the user
  // may not give it: keeping it is allowed while nothing that would repoint it changes.
  const credentialOptions = [
    ...(credentials ?? []).filter((c) => clouds.includes(c.provider)),
    ...(existing?.cloud_credential && !credentials?.some((c) => c.id === existing.cloud_credential!.id)
      ? [existing.cloud_credential]
      : []),
  ]
  const chosenCredential = credentialOptions.find((c) => c.id === credentialId)

  // Edit mode: once the catalog entry is available, lock role/connector and prefill name + config.
  // Secret fields are never surfaced (they come back as kv: refs) — they stay blank and are kept
  // unless the user types a new value.
  useEffect(() => {
    if (!existing || initDone) return
    const entry = catalog.find((c) => c.role === roleOf(existing.roles) && c.name === existing.connector)
    if (!entry) return
    const secretKeys = new Set(
      Object.entries(entry.config_schema.properties ?? {})
        .filter(([, p]) => p['x-secret'])
        .map(([k]) => k),
    )
    const cfg: Record<string, string> = {}
    for (const [k, v] of Object.entries(existing.config)) {
      if (secretKeys.has(k)) continue
      cfg[k] = v == null ? '' : String(v)
    }
    /* eslint-disable react-hooks/set-state-in-effect -- one-time hydration from async props, guarded by initDone */
    setRole(roleOf(existing.roles))
    setConnector(existing.connector)
    setName(existing.name)
    setConfig(cfg)
    setInitialConfig(cfg)
    setRestricted(existing.access_teams != null)
    setAccessTeams(existing.access_teams ?? [])
    setRunLimit(existing.max_concurrent_runs != null ? String(existing.max_concurrent_runs) : '')
    setInitDone(true)
    /* eslint-enable react-hooks/set-state-in-effect */
  }, [existing, catalog, initDone])

  const defaultsFor = (entry: ConnectorCatalogEntry | undefined): Record<string, string> => {
    const out: Record<string, string> = {}
    for (const [key, prop] of Object.entries(entry?.config_schema.properties ?? {})) {
      if (prop.default !== undefined) out[key] = String(prop.default)
    }
    return out
  }
  const changeRole = (r: Role) => {
    setRole(r)
    setConnector('')
    setConfig({})
    setFromStoreEdit({})
  }
  const pickConnector = (c: string) => {
    setConnector(c)
    setConfig(defaultsFor(forRole.find((x) => x.name === c)))
    // As the settings: a secret named in a store was named for the connector before.
    setFromStoreEdit({})
    // The limit's field was unmounted with the picker open, and comes back holding only what was
    // read: text the browser couldn't read went with it.
    setRunLimitUnread(false)
    setPickerOpen(false)
  }

  // The server keeps a stored secret only while every other setting is unchanged; otherwise
  // whoever can edit a connection could repoint it and receive the stored password.
  const settingsChanged =
    editing &&
    [...new Set([...Object.keys(config), ...Object.keys(initialConfig)])].some(
      (k) => !props[k]?.['x-secret'] && (config[k] ?? '') !== (initialConfig[k] ?? ''),
    )
  const storedSecret = (k: string) => editing && existing != null && isKeptSecret(existing.config[k])
  const keptSecret = (k: string) => storedSecret(k) && !settingsChanged
  const mustReenter = (k: string) => Boolean(props[k]?.['x-secret']) && storedSecret(k) && settingsChanged
  const missingRequired = Object.keys(props).filter((k) => {
    if (hidden(k)) return false // the credential signs in instead
    const from = props[k]?.['x-secret'] ? fromStore(k) : null
    if (from) return !from.store || !SECRET_NAME.test(from.secret.trim()) // read from a store: which, and what
    if ((config[k] ?? '').trim()) return false
    if (mustReenter(k)) return true
    if (!required.includes(k)) return false
    if (props[k]?.['x-secret'] && keptSecret(k)) return false // existing secret kept
    return true
  })
  const whyMissing = (k: string) => {
    const from = props[k]?.['x-secret'] ? fromStore(k) : null
    if (!from) return 'Fill in'
    return from.store && from.secret.trim()
      ? 'A secret is named with letters, digits and hyphens only: correct the name for'
      : 'Choose the secret store and name the secret for'
  }
  // Empty, or a whole number the API takes.
  const runLimitFits =
    !runLimitUnread &&
    (runLimit === '' ||
      (/^\d+$/.test(runLimit) && Number(runLimit) >= 1 && Number(runLimit) <= MAX_CONCURRENT_RUNS))
  const canSubmit =
    Boolean(connector) &&
    Boolean(name.trim()) &&
    missingRequired.length === 0 &&
    (!byCloud || Boolean(credentialId)) &&
    runLimitFits

  // Why the form can't be saved yet, on the line under its buttons, as the wizard says it.
  const why = !connector
    ? null
    : !name.trim()
      ? 'Name the connection.'
      : missingRequired.length > 0
        ? `${whyMissing(missingRequired[0])} ${props[missingRequired[0]]?.title ?? missingRequired[0]}.`
        : byCloud && !credentialId
          ? 'Choose a cloud credential.'
          : !runLimitFits
            ? 'Correct Runs at once.'
            : null

  const save = async () => {
    setError(null)
    setBusy(true)
    // Coerce numerics; drop empty optionals. Secret fields: send a new plaintext value if typed,
    // otherwise re-send the existing kv: ref so it is preserved.
    const built: Record<string, unknown> = {}
    for (const [key, prop] of Object.entries(props)) {
      const raw = config[key]
      if (hidden(key)) continue
      if (prop['x-secret']) {
        const from = fromStore(key)
        if (from) built[key] = storeRef(from)
        else if (raw && raw.trim()) built[key] = raw
        else if (keptSecret(key)) built[key] = existing!.config[key]
        // Left out, the API keeps the secret it has: one read from a store and given up is sent empty.
        else if (savedInStore(key)) built[key] = ''
        continue
      }
      if (raw === undefined || raw === '') continue
      built[key] = prop.type === 'integer' || prop.type === 'number' ? Number(raw) : raw
    }
    const access_teams = restricted ? accessTeams : null
    const max_concurrent_runs = runLimit === '' ? null : Number(runLimit)
    const signInWith = offersCloud ? { cloud_credential_id: byCloud ? credentialId : null } : {}
    try {
      const roles = ROLES_OF[role]
      if (editing && existing) {
        const body = { name, roles, config: built, access_teams, max_concurrent_runs, ...signInWith }
        // A change that moves pipelines restarts them from the beginning: the server says which,
        // and the save waits for a confirmation that names them. The save sends the pipelines
        // confirmed (none, here), so one that would restart others is refused, not done.
        const preview = await api.updateConnection(existing.id, body, { dryRun: true })
        if (!mounted.current) return
        setChecking({ body, restarted: preview.restarted })
      } else {
        setChecking({
          body: { name, roles, config: built, access_teams, max_concurrent_runs, ...signInWith },
          restarted: [],
        })
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save connection')
    } finally {
      setBusy(false)
    }
  }

  // The check asks about exactly what the save will send: for an edit, the connection it edits,
  // whose stored secrets the server uses as the save would.
  const runCheck = () => {
    const { body } = checking!
    const signIn = 'cloud_credential_id' in body ? { cloud_credential_id: body.cloud_credential_id } : {}
    return api.checkConnection(
      editing && existing
        ? { connection_id: existing.id, roles: body.roles, config: body.config, ...signIn }
        : { connector, roles: body.roles, config: body.config, ...signIn },
    )
  }

  // Saves exactly what was checked, whatever the fields say now, and for an edit only if it
  // still restarts exactly the pipelines named.
  const saveChecked = async () => {
    const { body, restarted } = checking!
    if (editing && existing) {
      const saved = await api.updateConnection(existing.id, {
        ...body,
        confirmed_restarts: restarted.map((p) => p.id),
      })
      savedAs.current = saved
    } else {
      await api.createConnection({ ...body, roles: body.roles!, connector })
      savedAs.current = undefined
    }
  }
  // The dialog stays, saying it saved over its checks; closing it is the way on.
  const savedAs = useRef<ConnectionUpdated | undefined>(undefined)
  const closeSaved = () => {
    setChecking(null)
    onCreated(savedAs.current)
  }

  const fieldId = (key: string) => `cf-${key}`
  const helpId = (key: string) => `cf-${key}-help`
  const describedBy = (key: string, prop: JsonSchemaProp) => (prop.description ? helpId(key) : undefined)
  const fieldHelp = (key: string, prop: JsonSchemaProp) =>
    prop.description ? <FieldHelp id={helpId(key)} text={prop.description} /> : null
  const requiredMark = (key: string) => (required.includes(key) ? <span aria-hidden="true"> *</span> : null)

  const fieldLabel = (key: string, prop: JsonSchemaProp) => (
    <span className="field-name">
      <label htmlFor={fieldId(key)} className="field-label">
        {labelText(key, prop)}
        {requiredMark(key)}
      </label>
    </span>
  )

  const isToggleProp = (prop: JsonSchemaProp) =>
    Boolean(prop.enum && prop.enum.length === 2 && prop.enum.every((v) => v === 'yes' || v === 'no'))

  // What a choice shows: a setting this connection was saved without runs on its default, which is
  // the one to show. Shown only: written into the settings it would read as a change of one, which
  // asks for every secret again.
  const choiceOf = (key: string, prop: JsonSchemaProp) => config[key] || String(prop.default ?? '')

  const renderField = (key: string, prop: JsonSchemaProp) => {
    if (isToggleProp(prop)) {
      const on = choiceOf(key, prop) === 'yes'
      return (
        <div key={key} className="field toggle-field">
          <span className="toggle-text">
            {fieldLabel(key, prop)}
            {fieldHelp(key, prop)}
          </span>
          <span className="switch">
            <input
              id={fieldId(key)}
              type="checkbox"
              role="switch"
              aria-describedby={describedBy(key, prop)}
              checked={on}
              onChange={(e) => setConfig((c) => ({ ...c, [key]: e.target.checked ? 'yes' : 'no' }))}
            />
            <span className="track" aria-hidden>
              <span className="knob" />
            </span>
          </span>
        </div>
      )
    }
    if (prop.enum) {
      // An optional field with no default of its own can go back to unset ('' is omitted on save),
      // so a radio group isn't a one-way door.
      const choices = [...(required.includes(key) || prop.default !== undefined ? [] : ['']), ...prop.enum]
      if (choices.length > RADIO_MAX) {
        return (
          <div key={key} className="field">
            {fieldLabel(key, prop)}
            <Select
              id={fieldId(key)}
              describedBy={describedBy(key, prop)}
              required={required.includes(key)}
              value={choiceOf(key, prop)}
              options={choices.map((opt) => ({ value: opt, label: opt || 'Default' }))}
              onChange={(v) => setConfig((c) => ({ ...c, [key]: v }))}
            />
            {fieldHelp(key, prop)}
          </div>
        )
      }
      return (
        <fieldset
          key={key}
          className="enum-field"
          aria-label={labelText(key, prop)}
          aria-describedby={describedBy(key, prop)}
        >
          <legend>
            <span className="field-name">
              {labelText(key, prop)}
              {requiredMark(key)}
            </span>
          </legend>
          {choices.length <= SEGMENTED_MAX ? (
            <Segmented
              name={key}
              value={choiceOf(key, prop)}
              options={choices.map((opt) => ({ value: opt, label: opt || 'Default' }))}
              onChange={(v) => setConfig((c) => ({ ...c, [key]: v }))}
            />
          ) : (
            <div className="radio-row">
              {choices.map((opt) => (
                <label key={opt} className="radio-inline">
                  <input
                    type="radio"
                    name={key}
                    value={opt}
                    checked={choiceOf(key, prop) === opt}
                    onChange={() => setConfig((c) => ({ ...c, [key]: opt }))}
                  />
                  {opt || 'Default'}
                </label>
              ))}
            </div>
          )}
          {fieldHelp(key, prop)}
        </fieldset>
      )
    }
    if (prop['x-secret'] && offersStores(key)) return renderSecret(key, prop)
    const secretKept = Boolean(prop['x-secret']) && keptSecret(key)
    const placeholder = secretKept
      ? '•••••••• unchanged'
      : prop.examples?.length
        ? String(prop.examples[0])
        : undefined
    const mustFill = (required.includes(key) && !secretKept) || mustReenter(key)
    return (
      <div key={key} className={prop['x-width'] === 'full' ? 'field wide' : 'field'}>
        {fieldLabel(key, prop)}
        {prop['x-multiline'] ? (
          // A PEM key is some 28 lines: a one-line box showed none of it, and dropped its line
          // breaks. Not masked, as no text box of lines can be; it is never shown again.
          <textarea
            id={fieldId(key)}
            className="key-text"
            aria-describedby={describedBy(key, prop)}
            rows={6}
            spellCheck={false}
            autoComplete="off"
            autoCapitalize="off"
            value={config[key] ?? ''}
            placeholder={placeholder}
            onChange={(e) => setConfig((c) => ({ ...c, [key]: e.target.value }))}
            required={mustFill}
          />
        ) : (
          <input
            id={fieldId(key)}
            aria-describedby={describedBy(key, prop)}
            type={inputType(prop)}
            // A browser offered to fill these with the sign-in to Ferryman itself.
            autoComplete={inputType(prop) === 'password' ? 'new-password' : 'off'}
            value={config[key] ?? ''}
            placeholder={placeholder}
            onChange={(e) => setConfig((c) => ({ ...c, [key]: e.target.value }))}
            required={mustFill}
          />
        )}
        {fieldHelp(key, prop)}
        {mustReenter(key) && (
          <span className="muted small">
            Re-enter the {labelText(key, prop).toLowerCase()} — connection settings changed.
          </span>
        )}
      </div>
    )
  }

  // A secret setting once there is a secret store to read it from: typed here, or a store and
  // the secret's name there. Without a store, the field is the plain one above.
  const renderSecret = (key: string, prop: JsonSchemaProp) => {
    const label = labelText(key, prop)
    const from = fromStore(key)
    const secretKept = keptSecret(key)
    const mustFill = (required.includes(key) && !secretKept) || mustReenter(key)
    const chosen = stores?.find((s) => s.id === from?.store)
    return (
      <fieldset key={key} className="enum-field secret-source">
        <legend>
          <span className="field-name">
            {label}
            {requiredMark(key)}
          </span>
        </legend>
        <Segmented
          name={`cf-${key}-from`}
          value={from ? 'store' : 'typed'}
          options={[
            { value: 'typed', label: 'Entered here' },
            { value: 'store', label: 'From a secret store' },
          ]}
          onChange={(v) =>
            setFromStoreEdit((e) => ({
              ...e,
              [key]:
                v === 'store' ? (savedInStore(key) ?? { store: stores?.[0]?.id ?? '', secret: '' }) : null,
            }))
          }
        />
        {from ? (
          <div className="field-pair">
            <div className="field">
              <span className="field-name">
                <label htmlFor={`${fieldId(key)}-store`} className="field-label">
                  Secret store<span aria-hidden="true"> *</span>
                </label>
              </span>
              <Select
                id={`${fieldId(key)}-store`}
                required
                placeholder="Choose a secret store"
                value={from.store}
                options={storeOptions(key)}
                onChange={(v) => setFromStoreEdit((e) => ({ ...e, [key]: { ...from, store: v } }))}
              />
            </div>
            <div className="field">
              <span className="field-name">
                <label htmlFor={`${fieldId(key)}-secret`} className="field-label">
                  Secret name<span aria-hidden="true"> *</span>
                </label>
              </span>
              <input
                id={`${fieldId(key)}-secret`}
                aria-describedby={`${fieldId(key)}-secret-help`}
                className="mono"
                value={from.secret}
                maxLength={127}
                spellCheck={false}
                autoCapitalize="off"
                required
                onChange={(e) =>
                  setFromStoreEdit((c) => ({ ...c, [key]: { ...from, secret: e.target.value } }))
                }
              />
              <FieldHelp
                id={`${fieldId(key)}-secret-help`}
                text={
                  chosen
                    ? `Read from the store at each connect, never kept here. ${chosen.name} gives out: ${givenOut(chosen.allowed_names)}.`
                    : 'Read from the store at each connect, never kept here.'
                }
              />
            </div>
          </div>
        ) : (
          <div className="field">
            {prop['x-multiline'] ? (
              <textarea
                id={fieldId(key)}
                className="key-text"
                aria-label={label}
                aria-describedby={describedBy(key, prop)}
                rows={6}
                spellCheck={false}
                autoComplete="off"
                autoCapitalize="off"
                value={config[key] ?? ''}
                placeholder={secretKept ? '•••••••• unchanged' : undefined}
                onChange={(e) => setConfig((c) => ({ ...c, [key]: e.target.value }))}
                required={mustFill}
              />
            ) : (
              <input
                id={fieldId(key)}
                aria-label={label}
                aria-describedby={describedBy(key, prop)}
                type="password"
                autoComplete="new-password"
                value={config[key] ?? ''}
                placeholder={secretKept ? '•••••••• unchanged' : undefined}
                onChange={(e) => setConfig((c) => ({ ...c, [key]: e.target.value }))}
                required={mustFill}
              />
            )}
            {fieldHelp(key, prop)}
            {mustReenter(key) && (
              <span className="muted small">
                Re-enter the {label.toLowerCase()} — connection settings changed.
              </span>
            )}
          </div>
        )}
      </fieldset>
    )
  }

  const entries = Object.entries(props)
  const connectionEntries = entries.filter(([, p]) => !isCredential(p))
  const credentialEntries = entries.filter(([, p]) => isCredential(p))
  const rows: [string, JsonSchemaProp][][] = []
  for (let i = 0; i < connectionEntries.length; i++) {
    const cur = connectionEntries[i]
    const next = connectionEntries[i + 1]
    const pairable = next && (next[1]['x-pair'] || (isToggleProp(cur[1]) && isToggleProp(next[1])))
    if (pairable) {
      rows.push([cur, next])
      i++
    } else {
      rows.push([cur])
    }
  }
  const shown = forRole.filter((c) => c.name.toLowerCase().includes(filter.toLowerCase()))

  const picking = pickerOpen && !editing

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!busy && canSubmit) void save()
  }

  return (
    // A real form: Enter submits, and the primary rule (`.form .actions
    // button[type='submit']`) styles the action — as a type="button" it rendered unstyled.
    // noValidate: canSubmit gates submission; browser bubbles would duplicate it.
    // While choosing, the role and connector cards stand on the page like the cards elsewhere
    // (pipeline detail), at the wide-form width; once a connector is picked its settings are a card.
    <form className={picking ? 'form picker-page' : 'card form form-page'} onSubmit={submit} noValidate>
      {error && <ErrorText>{error}</ErrorText>}

      {picking ? (
        <>
          {/* The wizard's option cards: a radio, a title and a line of what it means, the chosen
              one ringed in the accent. A segmented toggle marked the choice by one shade of fill. */}
          <fieldset className="picker-step">
            <legend>Role</legend>
            <div className="choice-grid">
              {offeredRoles.map((r) => (
                <label key={r} className={role === r ? 'option-card on' : 'option-card'}>
                  <input type="radio" name="cf-role" checked={role === r} onChange={() => changeRole(r)} />
                  <span>
                    <span className="t">{ROLE_LABELS[r]}</span>
                    <span className="d">{ROLE_HINTS[r]}</span>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
          <fieldset className="picker-step">
            <legend>Connector</legend>
            {forRole.length > 8 && (
              <input
                className="picker-filter"
                aria-label="Filter connectors"
                placeholder="Filter connectors…"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
            )}
            {shown.length === 0 && (
              <p className="muted small">
                {role === 'both'
                  ? 'No connector can be both a source and a destination.'
                  : `No ${role} connectors available.`}
              </p>
            )}
            {/* Picking one moves straight on to its settings, so these are buttons with a chevron,
                not radios. */}
            <div className="choice-grid">
              {shown.map((c) => (
                <button
                  key={c.name}
                  type="button"
                  className={connector === c.name ? 'option-card picker-card on' : 'option-card picker-card'}
                  onClick={() => pickConnector(c.name)}
                >
                  <ConnectorIcon connector={c.name} />
                  {/* Named by the catalog's display name alone, never the key a connection stores. */}
                  <span className="picker-text">
                    <span className="t">{c.display_name}</span>
                  </span>
                  <svg className="picker-chevron" viewBox="0 0 24 24" aria-hidden="true">
                    <path d="M9.5 6 15.5 12 9.5 18" />
                  </svg>
                </button>
              ))}
            </div>
          </fieldset>
        </>
      ) : (
        connector && (
          <div className="picker-summary">
            <span>
              {!editing && <span className="muted">{ROLE_LABELS[role]} · </span>}
              <strong>{selected?.display_name ?? connector}</strong>
            </span>
            {!editing && (
              <button type="button" className="link" onClick={() => setPickerOpen(true)}>
                Change
              </button>
            )}
          </div>
        )
      )}

      {connector && !pickerOpen && (
        <>
          <div className="field">
            <span className="field-name">
              <label htmlFor="cf-name" className="field-label">
                Name<span aria-hidden="true"> *</span>
              </label>
            </span>
            <input
              id="cf-name"
              value={name}
              maxLength={255}
              onChange={(e) => setName(e.target.value)}
              required
            />
          </div>
          {editing && (
            // The connector stays; what pipelines may do with it can change. A role pipelines
            // use can't be taken away: the server says which.
            <fieldset className="enum-field">
              <legend>
                <span className="field-name">Role</span>
              </legend>
              <Segmented
                name="cf-role"
                value={role}
                options={connectorRoles.map((r) => ({ value: r, label: ROLE_LABELS[r] }))}
                onChange={(v) => setRole(v as Role)}
              />
            </fieldset>
          )}
          {connectionEntries.length > 0 && <div className="form-section">Connection</div>}
          {rows.map((row) =>
            row.length === 2 ? (
              <div
                className={row[1][1]['x-width'] === 'short' ? 'field-pair short-end' : 'field-pair'}
                key={row[0][0]}
              >
                {row.map(([k, p]) => renderField(k, p))}
              </div>
            ) : (
              renderField(row[0][0], row[0][1])
            ),
          )}
          {credentialEntries.length > 0 && <div className="form-section">Credentials</div>}
          {offersCloud && (
            <fieldset className="enum-field">
              <legend>
                <span className="field-name">Sign in with</span>
              </legend>
              <div className="choice-grid">
                <label className={!byCloud ? 'option-card on' : 'option-card'}>
                  <input
                    type="radio"
                    name="cf-sign-in"
                    checked={!byCloud}
                    onChange={() => setSignInEdit('password')}
                  />
                  <span>
                    <span className="t">{ownSignIn}</span>
                    <span className="d">Entered here and stored encrypted.</span>
                  </span>
                </label>
                <label className={byCloud ? 'option-card on' : 'option-card'}>
                  <input
                    type="radio"
                    name="cf-sign-in"
                    checked={byCloud}
                    disabled={!byCloud && credentials !== null && credentialOptions.length === 0}
                    onChange={() => setSignInEdit('cloud')}
                  />
                  <span>
                    <span className="t">Cloud credential</span>
                    <span className="d">
                      A token from {clouds.map((c) => PROVIDER_NAMES[c]).join(' or ')}, made for each
                      connection.
                    </span>
                  </span>
                </label>
              </div>
              {credentials !== null && credentialOptions.length === 0 && (
                <p className="muted small">
                  There is no cloud credential you can use. An admin adds them under Organization.
                </p>
              )}
              {credentialsError && <ErrorText>{credentialsError}</ErrorText>}
            </fieldset>
          )}
          {storesError && <ErrorText>{storesError}</ErrorText>}
          {credentialEntries.filter(([k]) => !hidden(k)).map(([k, p]) => renderField(k, p))}
          {byCloud && (
            <div className="field">
              <span className="field-name">
                <label htmlFor="cf-cloud-credential" className="field-label">
                  Cloud credential<span aria-hidden="true"> *</span>
                </label>
              </span>
              <Select
                id="cf-cloud-credential"
                value={credentialId}
                placeholder="Choose a credential"
                options={credentialOptions.map((c) => ({
                  value: c.id,
                  label: c.name,
                  description: PROVIDER_NAMES[c.provider],
                }))}
                onChange={setCredentialEdit}
              />
              {chosenCredential && selected?.cloud_needs?.[chosenCredential.provider] && (
                <span className="muted small">{selected.cloud_needs[chosenCredential.provider]}</span>
              )}
            </div>
          )}
          <div className="form-section">Access</div>
          <fieldset className="enum-field">
            <legend>
              <span className="field-name">Who can use it</span>
            </legend>
            <div className="choice-grid">
              <label className={!restricted ? 'option-card on' : 'option-card'}>
                <input
                  type="radio"
                  name="cf-access"
                  checked={!restricted}
                  onChange={() => setRestricted(false)}
                />
                <span>
                  <span className="t">Everyone who can use connections</span>
                  <span className="d">Test it, list its tables and build pipelines on it.</span>
                </span>
              </label>
              <label className={restricted ? 'option-card on' : 'option-card'}>
                <input
                  type="radio"
                  name="cf-access"
                  checked={restricted}
                  onChange={() => setRestricted(true)}
                />
                <span>
                  <span className="t">Admins and the teams ticked</span>
                  <span className="d">
                    Everyone else still sees it and the pipelines on it, but can't use it, or change or run
                    those pipelines.
                  </span>
                </span>
              </label>
            </div>
            {restricted && (
              <div className="access-teams" role="group" aria-label="Teams that can use it">
                {teamOptionsError && <ErrorText>{teamOptionsError}</ErrorText>}
                {teamOptions?.map((option) => (
                  <label key={option.key} className="perm">
                    <input
                      type="checkbox"
                      checked={accessTeams.includes(option.key)}
                      onChange={(e) =>
                        setAccessTeams((current) =>
                          e.target.checked
                            ? [...current, option.key]
                            : current.filter((k) => k !== option.key),
                        )
                      }
                    />
                    {option.name}
                  </label>
                ))}
                {teamOptions && accessTeams.length === 0 && (
                  <span className="muted small">
                    With none ticked, only admins can use it.{teamOptions.length === 0 && ` ${NO_TEAMS}`}
                  </span>
                )}
              </div>
            )}
          </fieldset>
          <div className="form-section">Load</div>
          <div className="field">
            <label>
              Runs at once
              <input
                className="short"
                type="number"
                inputMode="numeric"
                min={1}
                max={MAX_CONCURRENT_RUNS}
                step={1}
                value={runLimit}
                aria-describedby={runLimitFits ? runLimitHintId : `${runLimitHintId} ${runLimitErrorId}`}
                aria-invalid={!runLimitFits || undefined}
                onChange={(e) => setRunLimit(e.target.value)}
                onInput={(e) => setRunLimitUnread(e.currentTarget.validity.badInput)}
              />
            </label>
            <FieldHelp
              id={runLimitHintId}
              text="The most runs that use this connection at one time. Empty: no limit."
            />
            {!runLimitFits && (
              <p className="error small" role="alert" id={runLimitErrorId}>
                Enter a whole number from 1 to {MAX_CONCURRENT_RUNS.toLocaleString('en-US')}, or leave it
                empty for no limit.
              </p>
            )}
          </div>
          {editing && (
            <p className="muted small">
              Pointing it somewhere else (another server, database, schema or container) restarts the
              pipelines it moves from the beginning, and drops a CDC pipeline's replication slot on the old
              server.
            </p>
          )}
          <div className="actions">
            <button type="submit" disabled={busy || !canSubmit} aria-describedby={why ? 'cf-why' : undefined}>
              <BusyLabel busy={busy} doing="Saving…">
                {editing ? 'Save changes' : 'Create connection'}
              </BusyLabel>
            </button>
            <button type="button" className="link" onClick={onCancel}>
              Cancel
            </button>
          </div>
          {why && (
            <p id="cf-why" className="muted small wizard-why">
              {why}
            </p>
          )}
        </>
      )}
      {checking && (
        <ConnectionCheckDialog
          title={checking.restarted.length > 0 ? 'Restart pipelines' : 'Check connection'}
          confirmLabel={
            checking.restarted.length > 0
              ? 'Save and restart'
              : editing
                ? 'Save changes'
                : 'Create connection'
          }
          danger={checking.restarted.length > 0}
          check={runCheck}
          onSave={saveChecked}
          onSaved={closeSaved}
          onCancel={() => setChecking(null)}
          warning={
            checking.restarted.length > 0 ? (
              <>
                <p>
                  This change points the connection somewhere else. These pipelines will read everything again
                  from the beginning, since what they read so far came from the old place:
                </p>
                <ul>
                  {checking.restarted.map((p) => (
                    <li key={p.id}>
                      <strong>{p.name}</strong>: its {p.ends.join(' and ')} moves
                      {p.drops_slot && '; its replication slot on the old server is dropped'}
                      {p.deletes_missing &&
                        "; rows the new source doesn't have are deleted from its destination"}
                    </li>
                  ))}
                </ul>
              </>
            ) : undefined
          }
        />
      )}
    </form>
  )
}
