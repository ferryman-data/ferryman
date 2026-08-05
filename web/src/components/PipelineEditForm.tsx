import { useEffect, useMemo, useState } from 'react'
import {
  api,
  type CatalogOptions,
  type Connection,
  type ConnectorCatalogEntry,
  type Pipeline,
} from '../api/client'
import { deleteStrategyDisabledReason, writeModeDisabledReason } from '../wizard/matrix'
import { useToast } from '../toast/ToastContext'

interface Props {
  pipeline: Pipeline
  onSaved: () => void
  onCancel: () => void
}

export default function PipelineEditForm({ pipeline, onSaved, onCancel }: Props) {
  const toast = useToast()
  const [options, setOptions] = useState<CatalogOptions | null>(null)
  const [connectors, setConnectors] = useState<ConnectorCatalogEntry[]>([])
  const [connections, setConnections] = useState<Connection[]>([])
  const [columns, setColumns] = useState<Record<string, string>>({})

  const [name, setName] = useState(pipeline.name)
  const [description, setDescription] = useState(pipeline.description ?? '')
  const [readStrategy, setReadStrategy] = useState(pipeline.read_strategy)
  const [cursorColumn, setCursorColumn] = useState(
    (pipeline.read_config as { cursor_column?: string } | null)?.cursor_column ?? '',
  )
  const [writeMode, setWriteMode] = useState(pipeline.write_mode)
  const [deleteStrategy, setDeleteStrategy] = useState(pipeline.delete_strategy)
  const [primaryKey, setPrimaryKey] = useState<string[]>(pipeline.primary_key_columns)
  const [scheduleType, setScheduleType] = useState(pipeline.schedule_type)
  const [intervalSeconds, setIntervalSeconds] = useState(
    (pipeline.schedule_config as { interval_seconds?: number } | null)?.interval_seconds ?? 900,
  )
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    void api.catalogOptions().then(setOptions).catch(() => undefined)
    void api.catalogConnectors().then(setConnectors).catch(() => undefined)
    void api.listConnections().then(setConnections).catch(() => undefined)
  }, [])

  // The route is locked, so the schema only has to be fetched once for the PK picker
  // and the cursor-column choices.
  useEffect(() => {
    void api
      .streamSchema(pipeline.source_connection_id, pipeline.stream)
      .then((s) => setColumns(s.columns))
      .catch(() => undefined)
  }, [pipeline.source_connection_id, pipeline.stream])

  const sourceConn = connections.find((c) => c.id === pipeline.source_connection_id)
  const destConn = connections.find((c) => c.id === pipeline.destination_connection_id)
  const sourceConnector = connectors.find(
    (c) => c.role === 'source' && c.name === sourceConn?.connector,
  )
  const destConnector = connectors.find(
    (c) => c.role === 'destination' && c.name === destConn?.connector,
  )
  const supportedRead = useMemo(
    () => sourceConnector?.supported_strategies ?? [],
    [sourceConnector],
  )

  const readReason = (rs: string) =>
    supportedRead.length && !supportedRead.includes(rs) ? `source doesn't support ${rs}` : null
  const writeReason = (m: string) => {
    if (destConnector && !destConnector.supported_write_modes?.includes(m))
      return `destination doesn't support ${m}`
    return options ? writeModeDisabledReason(m, readStrategy, options.constraints) : null
  }
  const deleteReason = (d: string) => {
    if (destConnector && !destConnector.supported_delete_strategies?.includes(d))
      return `destination doesn't support ${d}`
    return options ? deleteStrategyDisabledReason(d, readStrategy, options.constraints) : null
  }

  const togglePk = (col: string) =>
    setPrimaryKey((pk) => (pk.includes(col) ? pk.filter((c) => c !== col) : [...pk, col]))

  const pkChanged =
    [...primaryKey].sort().join(',') !== [...pipeline.primary_key_columns].sort().join(',')

  const canSave =
    Boolean(name.trim()) &&
    primaryKey.length > 0 &&
    !writeReason(writeMode) &&
    !deleteReason(deleteStrategy) &&
    (readStrategy !== 'INCREMENTAL' || Boolean(cursorColumn))

  const save = async () => {
    setError(null)
    setBusy(true)
    try {
      await api.updatePipeline(pipeline.id, {
        name,
        description: description.trim() ? description : null,
        read_strategy: readStrategy,
        read_config: readStrategy === 'INCREMENTAL' ? { cursor_column: cursorColumn } : null,
        write_mode: writeMode,
        delete_strategy: deleteStrategy,
        primary_key_columns: primaryKey,
        schedule_type: scheduleType,
        schedule_config:
          scheduleType === 'FIXED_INTERVAL' ? { interval_seconds: intervalSeconds } : null,
      })
      toast.success(`${name}: pipeline updated`)
      onSaved()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save pipeline')
    } finally {
      setBusy(false)
    }
  }

  const radio = (
    opt: { value: string; description: string },
    selected: string,
    onPick: (v: string) => void,
    reason: (v: string) => string | null,
  ) => {
    const why = reason(opt.value)
    return (
      <label key={opt.value} className={why ? 'opt disabled' : 'opt'}>
        <input
          type="radio"
          checked={selected === opt.value}
          disabled={Boolean(why)}
          onChange={() => onPick(opt.value)}
        />
        <span>
          <strong>{opt.value}</strong>
          <span className="muted"> — {opt.description}</span>
          {why && <span className="error"> · {why}</span>}
        </span>
      </label>
    )
  }

  return (
    <div className="card form wizard full">
      <div className="summary small">
        <span className="muted">Route (not editable) · </span>
        <span className="mono">{sourceConn?.name ?? '—'}</span>
        <span className="muted"> . </span>
        <span className="mono">{pipeline.stream}</span>
        <span className="muted"> → </span>
        <span className="mono">{destConn?.name ?? '—'}</span>
      </div>

      {error && <p className="error">{error}</p>}

      <label>
        Name
        <input value={name} onChange={(e) => setName(e.target.value)} required />
      </label>
      <label>
        Description
        <input value={description} onChange={(e) => setDescription(e.target.value)} />
      </label>

      {options && (
        <>
          <div className="label">Read strategy</div>
          {options.read_strategies.map((o) => radio(o, readStrategy, setReadStrategy, readReason))}
          {readStrategy === 'INCREMENTAL' && (
            <label>
              Cursor column
              <select value={cursorColumn} onChange={(e) => setCursorColumn(e.target.value)}>
                <option value="">Select a column…</option>
                {Object.keys(columns).map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </label>
          )}

          <div className="label">Write mode</div>
          {options.write_modes.map((o) => radio(o, writeMode, setWriteMode, writeReason))}

          <div className="label">Delete handling</div>
          {options.delete_strategies.map((o) =>
            radio(o, deleteStrategy, setDeleteStrategy, deleteReason),
          )}

          <div className="label">Primary key (the dedup key)</div>
          <div className="pk">
            {Object.keys(columns).map((c) => (
              <label key={c} className="chip">
                <input
                  type="checkbox"
                  checked={primaryKey.includes(c)}
                  onChange={() => togglePk(c)}
                />{' '}
                {c}
              </label>
            ))}
          </div>
          {pkChanged && (
            <p className="error small">
              Changing the primary key makes the next run create a unique index on the new key.
              If the destination table already holds duplicates on it, that run ends in
              CONFIG_ERROR until the data is cleaned up.
            </p>
          )}

          <div className="label">Schedule</div>
          {options.schedule_types
            .filter((o) => o.value !== 'MANUAL')
            .map((o) => radio(o, scheduleType, setScheduleType, () => null))}
          {scheduleType === 'FIXED_INTERVAL' && (
            <label>
              Interval (seconds)
              <input
                type="number"
                value={intervalSeconds}
                onChange={(e) => setIntervalSeconds(Number(e.target.value))}
              />
            </label>
          )}
        </>
      )}

      <div className="actions">
        <button type="button" disabled={busy || !canSave} onClick={() => void save()}>
          {busy ? 'Saving…' : 'Save changes'}
        </button>
        <button type="button" className="link" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  )
}
