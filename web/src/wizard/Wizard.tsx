import { useEffect, useMemo, useState } from 'react'
import {
  api,
  type CatalogOptions,
  type Connection,
  type ConnectorCatalogEntry,
  type ValidateResult,
} from '../api/client'
import { deleteStrategyDisabledReason, writeModeDisabledReason } from './matrix'

const STEPS = ['Source & table', 'Read strategy', 'Destination', 'Write behavior', 'Schedule', 'Review']

export default function Wizard({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const [step, setStep] = useState(0)
  const [connections, setConnections] = useState<Connection[]>([])
  const [connectors, setConnectors] = useState<ConnectorCatalogEntry[]>([])
  const [options, setOptions] = useState<CatalogOptions | null>(null)

  const [sourceConnId, setSourceConnId] = useState('')
  const [stream, setStream] = useState('')
  const [streams, setStreams] = useState<string[]>([])
  const [columns, setColumns] = useState<Record<string, string>>({})
  const [readStrategy, setReadStrategy] = useState('FULL_LOAD')
  const [cursorColumn, setCursorColumn] = useState('')
  const [destConnId, setDestConnId] = useState('')
  const [writeMode, setWriteMode] = useState('MERGE')
  const [deleteStrategy, setDeleteStrategy] = useState('IGNORE')
  const [primaryKey, setPrimaryKey] = useState<string[]>([])
  const [scheduleType, setScheduleType] = useState('FIXED_INTERVAL')
  const [intervalSeconds, setIntervalSeconds] = useState(900)
  const [name, setName] = useState('')
  const [validation, setValidation] = useState<ValidateResult | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    void api.listConnections().then(setConnections)
    void api.catalogConnectors().then(setConnectors)
    void api.catalogOptions().then(setOptions)
  }, [])

  const sourceConns = connections.filter((c) => c.role === 'source')
  const destConns = connections.filter((c) => c.role === 'destination')
  const sourceConn = connections.find((c) => c.id === sourceConnId)
  const destConn = connections.find((c) => c.id === destConnId)
  const sourceConnector = connectors.find((c) => c.role === 'source' && c.name === sourceConn?.connector)
  const destConnector = connectors.find((c) => c.role === 'destination' && c.name === destConn?.connector)
  const supportedRead = useMemo(() => sourceConnector?.supported_strategies ?? [], [sourceConnector])

  const readReason = (rs: string) => (supportedRead.includes(rs) ? null : `source doesn't support ${rs}`)
  const writeReason = (m: string) => {
    if (destConnector && !destConnector.supported_write_modes?.includes(m)) return `destination doesn't support ${m}`
    return options ? writeModeDisabledReason(m, readStrategy, options.constraints) : null
  }
  const deleteReason = (d: string) => {
    if (destConnector && !destConnector.supported_delete_strategies?.includes(d)) return `destination doesn't support ${d}`
    return options ? deleteStrategyDisabledReason(d, readStrategy, options.constraints) : null
  }

  // Keep write mode / delete strategy valid as the read strategy or destination changes.
  useEffect(() => {
    if (!options) return
    if (writeReason(writeMode)) {
      const ok = options.write_modes.find((m) => !writeReason(m.value))
      if (ok) setWriteMode(ok.value)
    }
    if (deleteReason(deleteStrategy)) {
      const ok = options.delete_strategies.find((d) => !deleteReason(d.value))
      if (ok) setDeleteStrategy(ok.value)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [readStrategy, destConnId, options])

  const selectSource = async (id: string) => {
    setSourceConnId(id)
    setStream('')
    setColumns({})
    setStreams([])
    if (id) {
      try {
        setStreams((await api.listStreams(id)).streams)
      } catch (e) {
        setError(String(e))
      }
    }
  }
  const selectStream = async (s: string) => {
    setStream(s)
    if (sourceConnId && s) {
      try {
        setColumns((await api.streamSchema(sourceConnId, s)).columns)
      } catch (e) {
        setError(String(e))
      }
    }
  }

  const togglePk = (col: string) =>
    setPrimaryKey((pk) => (pk.includes(col) ? pk.filter((c) => c !== col) : [...pk, col]))

  const canNext = () => {
    if (step === 0) return Boolean(sourceConnId && stream)
    if (step === 1) return Boolean(readStrategy) && (readStrategy !== 'INCREMENTAL' || Boolean(cursorColumn))
    if (step === 2) return Boolean(destConnId)
    if (step === 3) return primaryKey.length > 0 && !writeReason(writeMode) && !deleteReason(deleteStrategy)
    if (step === 4) return Boolean(scheduleType)
    return true
  }

  const doValidate = async () => {
    setValidation(
      await api.validatePipeline({
        source_connection_id: sourceConnId,
        destination_connection_id: destConnId,
        read_strategy: readStrategy,
        write_mode: writeMode,
        delete_strategy: deleteStrategy,
        primary_key_columns: primaryKey,
      }),
    )
  }
  const doCreate = async () => {
    setError(null)
    try {
      await api.createPipeline({
        name,
        source_connection_id: sourceConnId,
        destination_connection_id: destConnId,
        stream,
        read_strategy: readStrategy,
        write_mode: writeMode,
        delete_strategy: deleteStrategy,
        primary_key_columns: primaryKey,
        read_config: readStrategy === 'INCREMENTAL' ? { cursor_column: cursorColumn } : null,
        schedule_type: scheduleType,
        schedule_config: scheduleType === 'FIXED_INTERVAL' ? { interval_seconds: intervalSeconds } : null,
      })
      onDone()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to create pipeline')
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
    <div className="card form wizard">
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
          <label>
            Source connection
            <select value={sourceConnId} onChange={(e) => void selectSource(e.target.value)}>
              <option value="">—</option>
              {sourceConns.map((c) => (
                <option key={c.id} value={c.id}>{c.name} ({c.connector})</option>
              ))}
            </select>
          </label>
          {streams.length > 0 && (
            <label>
              Table / stream
              <select value={stream} onChange={(e) => void selectStream(e.target.value)}>
                <option value="">—</option>
                {streams.map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
            </label>
          )}
          {Object.keys(columns).length > 0 && (
            <div className="muted small">
              {Object.keys(columns).length} columns: {Object.keys(columns).join(', ')}
            </div>
          )}
        </>
      )}

      {step === 1 && options && (
        <>
          {options.read_strategies.map((o) => radio(o, readStrategy, setReadStrategy, readReason))}
          {readStrategy === 'INCREMENTAL' && (
            <label>
              Cursor column
              <select value={cursorColumn} onChange={(e) => setCursorColumn(e.target.value)}>
                <option value="">—</option>
                {Object.keys(columns).map((c) => <option key={c} value={c}>{c}</option>)}
              </select>
            </label>
          )}
        </>
      )}

      {step === 2 && (
        <label>
          Destination connection
          <select value={destConnId} onChange={(e) => setDestConnId(e.target.value)}>
            <option value="">—</option>
            {destConns.map((c) => <option key={c.id} value={c.id}>{c.name} ({c.connector})</option>)}
          </select>
          <span className="muted small">Target table = source table ({stream}) in the destination schema.</span>
        </label>
      )}

      {step === 3 && options && (
        <>
          <div className="label">Write mode</div>
          {options.write_modes.map((o) => radio(o, writeMode, setWriteMode, writeReason))}
          <div className="label">Delete handling</div>
          {options.delete_strategies.map((o) => radio(o, deleteStrategy, setDeleteStrategy, deleteReason))}
          <div className="label">Primary key (required — the dedup key)</div>
          <div className="pk">
            {Object.keys(columns).map((c) => (
              <label key={c} className="chip">
                <input type="checkbox" checked={primaryKey.includes(c)} onChange={() => togglePk(c)} /> {c}
              </label>
            ))}
          </div>
        </>
      )}

      {step === 4 && options && (
        <>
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

      {step === 5 && (
        <>
          <label>
            Pipeline name
            <input value={name} onChange={(e) => setName(e.target.value)} required />
          </label>
          <div className="summary muted small">
            {sourceConn?.name}.{stream} → {destConn?.name} · {readStrategy} · {writeMode} ·
            {' '}delete {deleteStrategy} · PK ({primaryKey.join(', ')}) · {scheduleType}
          </div>
          <button type="button" className="link" onClick={() => void doValidate()}>
            Run pre-flight validation
          </button>
          {validation && (
            <p className={validation.valid ? 'ok' : 'error'}>
              {validation.valid ? '✓ valid' : `✕ ${validation.errors.join('; ')}`}
            </p>
          )}
        </>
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
          <button type="button" disabled={!name} onClick={() => void doCreate()}>
            Create pipeline
          </button>
        )}
        <button type="button" className="link" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  )
}
