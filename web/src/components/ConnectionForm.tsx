import { useMemo, useState, type ReactElement } from 'react'
import { api, type ConnectorCatalogEntry, type JsonSchemaProp } from '../api/client'

interface Props {
  catalog: ConnectorCatalogEntry[]
  onCreated: () => void
  onCancel: () => void
}

type Role = 'source' | 'destination'

const STEPS = ['Type', 'Configure', 'Review']

function inputType(prop: JsonSchemaProp): string {
  if (prop['x-secret']) return 'password'
  if (prop.type === 'integer' || prop.type === 'number') return 'number'
  return 'text'
}

export default function ConnectionForm({ catalog, onCreated, onCancel }: Props) {
  const [step, setStep] = useState(0)
  const [role, setRole] = useState<Role>('source')
  const forRole = useMemo(() => catalog.filter((c) => c.role === role), [catalog, role])
  const [connector, setConnector] = useState('')
  const [name, setName] = useState('')
  const [config, setConfig] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const selected = forRole.find((c) => c.name === connector)
  const props = selected?.config_schema.properties ?? {}
  const required = selected?.config_schema.required ?? []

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

  const missingRequired = required.filter((k) => !(config[k] ?? '').trim())
  const canNext = () => {
    if (step === 0) return Boolean(connector)
    if (step === 1) return Boolean(name.trim()) && missingRequired.length === 0
    return true
  }

  const create = async () => {
    setError(null)
    setBusy(true)
    // Coerce numeric fields; drop empty optional values.
    const built: Record<string, unknown> = {}
    for (const [key, prop] of Object.entries(props)) {
      const raw = config[key]
      if (raw === undefined || raw === '') continue
      built[key] = prop.type === 'integer' || prop.type === 'number' ? Number(raw) : raw
    }
    try {
      await api.createConnection({ name, role, connector, config: built })
      onCreated()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create connection')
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
      {key}
      {required.includes(key) ? ' *' : ''}
      {fieldTip(prop)}
    </span>
  )

  const renderField = (key: string, prop: JsonSchemaProp) => {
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
    return (
      <label key={key}>
        {fieldLabel(key, prop)}
        <input
          type={inputType(prop)}
          value={config[key] ?? ''}
          onChange={(e) => setConfig((c) => ({ ...c, [key]: e.target.value }))}
          required={required.includes(key)}
        />
      </label>
    )
  }

  // Lay runs of consecutive enum (radio-group) fields side by side in a 2-column grid;
  // scalar fields stay single-column. Keeps schema order.
  const renderFields = () => {
    const entries = Object.entries(props)
    const out: ReactElement[] = []
    let i = 0
    while (i < entries.length) {
      if (entries[i][1].enum) {
        const group: [string, JsonSchemaProp][] = []
        while (i < entries.length && entries[i][1].enum) {
          group.push(entries[i])
          i++
        }
        out.push(
          <div key={`grid-${group[0][0]}`} className="field-grid">
            {group.map(([k, p]) => renderField(k, p))}
          </div>,
        )
      } else {
        out.push(renderField(entries[i][0], entries[i][1]))
        i++
      }
    }
    return out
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

      {step === 0 && (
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
        <>
          <label>
            Name
            <input value={name} onChange={(e) => setName(e.target.value)} required />
          </label>
          {renderFields()}
        </>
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
                  <dt className="muted">{key}</dt>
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
          <button type="button" disabled={busy} onClick={() => void create()}>
            {busy ? 'Creating…' : 'Create'}
          </button>
        )}
        <button type="button" className="link" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  )
}
