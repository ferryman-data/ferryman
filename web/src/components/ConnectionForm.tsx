import { useMemo, useState, type FormEvent } from 'react'
import { api, type ConnectorCatalogEntry } from '../api/client'

interface Props {
  catalog: ConnectorCatalogEntry[]
  onCreated: () => void
  onCancel: () => void
}

type Role = 'source' | 'destination'

function inputType(prop: { type?: string; 'x-secret'?: boolean }): string {
  if (prop['x-secret']) return 'password'
  if (prop.type === 'integer' || prop.type === 'number') return 'number'
  return 'text'
}

export default function ConnectionForm({ catalog, onCreated, onCancel }: Props) {
  const [role, setRole] = useState<Role>('source')
  const forRole = useMemo(() => catalog.filter((c) => c.role === role), [catalog, role])
  const [connector, setConnector] = useState(forRole[0]?.name ?? '')
  const [name, setName] = useState('')
  const [config, setConfig] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const selected = forRole.find((c) => c.name === connector) ?? forRole[0]
  const props = selected?.config_schema.properties ?? {}
  const required = selected?.config_schema.required ?? []

  const changeRole = (r: Role) => {
    setRole(r)
    const first = catalog.find((c) => c.role === r)?.name ?? ''
    setConnector(first)
    setConfig({})
  }

  const submit = async (e: FormEvent) => {
    e.preventDefault()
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

  return (
    <form className="card form" onSubmit={submit}>
      <h3>New connection</h3>
      <label>
        Name
        <input value={name} onChange={(e) => setName(e.target.value)} required />
      </label>
      <label>
        Role
        <select value={role} onChange={(e) => changeRole(e.target.value as Role)}>
          <option value="source">source</option>
          <option value="destination">destination</option>
        </select>
      </label>
      <label>
        Connector
        <select value={connector} onChange={(e) => setConnector(e.target.value)}>
          {forRole.map((c) => (
            <option key={c.name} value={c.name}>
              {c.name}
            </option>
          ))}
        </select>
      </label>

      {Object.entries(props).map(([key, prop]) => (
        <label key={key}>
          {key}
          {required.includes(key) ? ' *' : ''}
          <input
            type={inputType(prop)}
            value={config[key] ?? ''}
            onChange={(e) => setConfig((c) => ({ ...c, [key]: e.target.value }))}
            required={required.includes(key)}
          />
        </label>
      ))}

      {error && <p className="error">{error}</p>}
      <div className="actions">
        <button type="submit" disabled={busy}>
          {busy ? 'Creating…' : 'Create'}
        </button>
        <button type="button" className="link" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  )
}
