import { useEffect, useMemo, useState } from 'react'
import { api, type Connection, type ConnectorCatalogEntry, type JsonSchemaProp } from '../api/client'

// "host" -> "Host", "connection_string" -> "Connection String" — consistent with "Name".
const labelText = (key: string) =>
  key.replace(/_/g, ' ').replace(/\b\w/g, (m) => m.toUpperCase())

const isKeptSecret = (v: unknown): v is string => typeof v === 'string' && v.startsWith('kv:')

interface Props {
  catalog: ConnectorCatalogEntry[]
  onCreated: () => void
  onCancel: () => void
  existing?: Connection
}

type Role = 'source' | 'destination'

const STEPS = ['Type', 'Configure', 'Review']

function inputType(prop: JsonSchemaProp): string {
  if (prop['x-secret']) return 'password'
  if (prop.type === 'integer' || prop.type === 'number') return 'number'
  return 'text'
}

export default function ConnectionForm({ catalog, onCreated, onCancel, existing }: Props) {
  const editing = Boolean(existing)
  const [step, setStep] = useState(0)
  const [role, setRole] = useState<Role>('source')
  const forRole = useMemo(() => catalog.filter((c) => c.role === role), [catalog, role])
  const [connector, setConnector] = useState('')
  const [name, setName] = useState('')
  const [config, setConfig] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [initDone, setInitDone] = useState(false)

  const selected = forRole.find((c) => c.name === connector)
  const props = selected?.config_schema.properties ?? {}
  const required = selected?.config_schema.required ?? []

  // Edit mode: once the catalog entry is available, lock role/connector and prefill name + config.
  // Secret fields are never surfaced (they come back as kv: refs) — they stay blank and are kept
  // unless the user types a new value.
  useEffect(() => {
    if (!existing || initDone) return
    const entry = catalog.find((c) => c.role === existing.role && c.name === existing.connector)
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
    setRole(existing.role as Role)
    setConnector(existing.connector)
    setName(existing.name)
    setConfig(cfg)
    setStep(1)
    setInitDone(true)
    /* eslint-enable react-hooks/set-state-in-effect */
  }, [existing, catalog, initDone])

  const defaultsFor = (entry: ConnectorCatalogEntry | undefined): Record<string, string> => {
    const out: Record<string, string> = {}
    for (const [key, prop] of Object.entries(entry?.config_schema.properties ?? {})) {
      if (prop.default !== undefined) out[key] = prop.default
    }
    return out
  }
  const changeRole = (r: Role) => {
    setRole(r)
    setConnector('')
    setConfig({})
  }
  const changeConnector = (c: string) => {
    setConnector(c)
    setConfig(defaultsFor(forRole.find((x) => x.name === c)))
  }

  const keptSecret = (k: string) => editing && existing != null && isKeptSecret(existing.config[k])
  const missingRequired = required.filter((k) => {
    if ((config[k] ?? '').trim()) return false
    if (props[k]?.['x-secret'] && keptSecret(k)) return false // existing secret kept
    return true
  })
  const canNext = () => {
    if (step === 0) return Boolean(connector)
    if (step === 1) return Boolean(name.trim()) && missingRequired.length === 0
    return true
  }

  const save = async () => {
    setError(null)
    setBusy(true)
    // Coerce numerics; drop empty optionals. Secret fields: send a new plaintext value if typed,
    // otherwise re-send the existing kv: ref so it is preserved.
    const built: Record<string, unknown> = {}
    for (const [key, prop] of Object.entries(props)) {
      const raw = config[key]
      if (prop['x-secret']) {
        if (raw && raw.trim()) built[key] = raw.trim()
        else if (keptSecret(key)) built[key] = existing!.config[key]
        continue
      }
      if (raw === undefined || raw === '') continue
      built[key] = prop.type === 'integer' || prop.type === 'number' ? Number(raw) : raw
    }
    try {
      if (editing && existing) await api.updateConnection(existing.id, { name, config: built })
      else await api.createConnection({ name, role, connector, config: built })
      onCreated()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save connection')
    } finally {
      setBusy(false)
    }
  }

  const fieldTip = (prop: JsonSchemaProp) =>
    prop.description ? (
      <span className="tip" data-tip={prop.description} title={prop.description}>
        ⓘ
      </span>
    ) : null

  const fieldLabel = (key: string, prop: JsonSchemaProp) => (
    <span className="field-name">
      {labelText(key)}
      {required.includes(key) ? ' *' : ''}
      {fieldTip(prop)}
    </span>
  )

  const renderField = (key: string, prop: JsonSchemaProp) => {
    if (prop.enum && prop.enum.length === 2 && prop.enum.every((v) => v === 'yes' || v === 'no')) {
      const on = (config[key] ?? '') === 'yes'
      return (
        <label key={key} className="toggle-field">
          {fieldLabel(key, prop)}
          <span className="switch">
            <input
              type="checkbox"
              role="switch"
              checked={on}
              onChange={(e) => setConfig((c) => ({ ...c, [key]: e.target.checked ? 'yes' : 'no' }))}
            />
            <span className="track" aria-hidden>
              <span className="knob" />
            </span>
          </span>
        </label>
      )
    }
    if (prop.enum) {
      return (
        <fieldset key={key} className="enum-field" aria-label={key}>
          <legend>{fieldLabel(key, prop)}</legend>
          <div className="radio-row">
            {prop.enum.map((opt) => (
              <label key={opt} className="radio-inline">
                <input
                  type="radio"
                  name={key}
                  value={opt}
                  checked={(config[key] ?? '') === opt}
                  onChange={() => setConfig((c) => ({ ...c, [key]: opt }))}
                />
                {opt}
              </label>
            ))}
          </div>
        </fieldset>
      )
    }
    const secretKept = Boolean(prop['x-secret']) && keptSecret(key)
    return (
      <label key={key}>
        {fieldLabel(key, prop)}
        <input
          type={inputType(prop)}
          value={config[key] ?? ''}
          placeholder={secretKept ? '•••••••• unchanged' : undefined}
          onChange={(e) => setConfig((c) => ({ ...c, [key]: e.target.value }))}
          required={required.includes(key) && !secretKept}
        />
      </label>
    )
  }

  return (
    <div className="card form wizard full">
      <div className="steps">
        {STEPS.map((label, i) => (
          <span key={label} className={i === step ? 'step active' : i < step ? 'step done' : 'step'}>
            {i + 1}. {label}
          </span>
        ))}
      </div>
      {error && <p className="error">{error}</p>}

      {step === 0 && editing && (
        <p className="muted">
          Editing <strong>{connector}</strong> ({role}). Role and connector can’t be changed — create
          a new connection to use a different one.
        </p>
      )}

      {step === 0 && !editing && (
        <>
          <div className="label">Role</div>
          {(['source', 'destination'] as Role[]).map((r) => (
            <label key={r} className="opt">
              <input type="radio" checked={role === r} onChange={() => changeRole(r)} />
              <span>
                <strong>{r}</strong>
                <span className="muted"> — {r === 'source' ? 'where data is read from' : 'where data is written to'}</span>
              </span>
            </label>
          ))}
          <div className="label">Connector</div>
          {forRole.length === 0 && <p className="muted small">No {role} connectors available.</p>}
          {forRole.map((c) => (
            <label key={c.name} className="opt">
              <input
                type="radio"
                checked={connector === c.name}
                onChange={() => changeConnector(c.name)}
              />
              <span>
                <strong>{c.name}</strong>
              </span>
            </label>
          ))}
        </>
      )}

      {step === 1 && (
        <div className="field-grid">
          <label>
            Name
            <input value={name} onChange={(e) => setName(e.target.value)} required />
          </label>
          {Object.entries(props).map(([key, prop]) => renderField(key, prop))}
        </div>
      )}

      {step === 2 && (
        <div className="summary small">
          <div>
            <strong>{name}</strong> · {role} · {connector}
          </div>
          <dl className="kv">
            {Object.entries(props)
              .filter(([key]) => (config[key] ?? '') !== '')
              .map(([key, prop]) => (
                <div key={key}>
                  <dt className="muted">{labelText(key)}</dt>
                  <dd className="mono">{prop['x-secret'] ? '••••••••' : config[key]}</dd>
                </div>
              ))}
          </dl>
        </div>
      )}

      <div className="actions">
        {step > 0 && (
          <button type="button" className="link" onClick={() => setStep((s) => s - 1)}>
            Back
          </button>
        )}
        {step < STEPS.length - 1 ? (
          <button type="button" disabled={!canNext()} onClick={() => setStep((s) => s + 1)}>
            Next
          </button>
        ) : (
          <button type="button" disabled={busy} onClick={() => void save()}>
            {busy ? 'Saving…' : editing ? 'Save changes' : 'Create'}
          </button>
        )}
        <button type="button" className="link" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  )
}
