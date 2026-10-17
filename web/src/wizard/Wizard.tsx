import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import {
  api,
  type CatalogOptions,
  type Connection,
  type ConnectorCatalogEntry,
  type ValidateResult,
} from '../api/client'
import { deleteStrategyInvalidReason, writeModeInvalidReason } from './matrix'
import { suggestName } from '../lib/schedule'
import RouteStep from './RouteStep'
import BehaviorStep from './BehaviorStep'
import ScheduleStep from './ScheduleStep'
import { buildScheduleConfig } from '../lib/schedule'
import { useLatestRequest } from '../lib/latest'
import { loadFailed } from '../lib/errors'
import { clearDraft, loadDraft, saveDraft } from './draft'

const STEPS = ['Route', 'Behavior', 'Schedule & review']

function configuredValue(conn: Connection | undefined, key: string): string {
  const v = conn?.config[key]
  return typeof v === 'string' ? v : ''
}

export default function Wizard({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const [draft] = useState(loadDraft)
  const [params, setParams] = useSearchParams()
  const heading = useRef<HTMLHeadingElement>(null)
  const [connections, setConnections] = useState<Connection[]>([])
  const [connectors, setConnectors] = useState<ConnectorCatalogEntry[]>([])
  const [options, setOptions] = useState<CatalogOptions | null>(null)

  const [sourceConnId, setSourceConnId] = useState(draft.sourceConnId ?? '')
  const [namespace, setNamespace] = useState(draft.namespace ?? '')
  const [namespaces, setNamespaces] = useState<string[] | null>(null)
  const [stream, setStream] = useState(draft.stream ?? '')
  const [streams, setStreams] = useState<string[]>([])
  const [taken, setTaken] = useState<Record<string, { id: string; name: string }>>({})
  const [columns, setColumns] = useState<Record<string, string>>({})
  const [readStrategy, setReadStrategy] = useState(draft.readStrategy ?? 'FULL_LOAD')
  const [cursorColumn, setCursorColumn] = useState(draft.cursorColumn ?? '')
  const [destConnId, setDestConnId] = useState(draft.destConnId ?? '')
  const [writeMode, setWriteMode] = useState(draft.writeMode ?? 'MERGE')
  const [deleteStrategy, setDeleteStrategy] = useState(draft.deleteStrategy ?? 'IGNORE')
  const [primaryKey, setPrimaryKey] = useState<string[]>(draft.primaryKey ?? [])
  const [scheduleType, setScheduleType] = useState(draft.scheduleType ?? 'FIXED_INTERVAL')
  const [intervalSeconds, setIntervalSeconds] = useState(draft.intervalSeconds ?? 900)
  const [slaSeconds, setSlaSeconds] = useState(draft.slaSeconds ?? 3600)
  const [minIntervalSeconds, setMinIntervalSeconds] = useState(draft.minIntervalSeconds ?? 60)
  const [name, setName] = useState(draft.name ?? '')
  const [nameTouched, setNameTouched] = useState(draft.nameTouched ?? false)

  useEffect(() => {
    saveDraft({
      sourceConnId,
      namespace,
      stream,
      destConnId,
      readStrategy,
      cursorColumn,
      writeMode,
      deleteStrategy,
      primaryKey,
      scheduleType,
      intervalSeconds,
      slaSeconds,
      minIntervalSeconds,
      name,
      nameTouched,
    })
  }, [
    sourceConnId,
    namespace,
    stream,
    destConnId,
    readStrategy,
    cursorColumn,
    writeMode,
    deleteStrategy,
    primaryKey,
    scheduleType,
    intervalSeconds,
    slaSeconds,
    minIntervalSeconds,
    name,
    nameTouched,
  ])

  // The step lives in the URL (?step=2) so a reload, Back/Forward and a trip out to add a
  // connection return to it. A URL can name a step the draft hasn't reached — a stale link,
  // or a draft another tab cleared — so it is capped at the first incomplete step.
  // Only an integer names a step: 2.5 gave a fractional index that matched no step, and the
  // page was an empty card.
  const sourceConn = connections.find((c) => c.id === sourceConnId)
  const sourceConnector = connectors.find((c) => c.role === 'source' && c.name === sourceConn?.connector)
  const namespaceInfo = sourceConnector?.namespace
  const configuredNamespace = namespaceInfo ? configuredValue(sourceConn, namespaceInfo.key) : ''
  const needsNamespace = Boolean(namespaceInfo) && !configuredNamespace
  // What the pipeline carries: only a choice the connection did not already make for it.
  const chosenNamespace = needsNamespace ? namespace : ''

  const rawStep = params.get('step')
  const requestedStep = Number(rawStep)
  const requested = Math.min(
    Math.max((Number.isInteger(requestedStep) ? requestedStep : 1) - 1, 0),
    STEPS.length - 1,
  )
  const reachable =
    !sourceConnId || (needsNamespace && !namespace) || !stream || !destConnId
      ? 0
      : primaryKey.length === 0 || (readStrategy === 'INCREMENTAL' && !cursorColumn)
        ? 1
        : 2
  const step = Math.min(requested, reachable)
  const goTo = (n: number, replace = false) => setParams({ step: String(n + 1) }, { replace })
  useEffect(() => {
    if (rawStep !== null && rawStep !== String(step + 1)) {
      setParams({ step: String(step + 1) }, { replace: true })
    }
  }, [rawStep, step, setParams])

  const shownStep = useRef(step)
  // A step change replaces the form under the focused button; moving focus to the new
  // heading keeps the user's place and makes screen readers announce the step.
  useEffect(() => {
    if (shownStep.current === step) return
    shownStep.current = step
    heading.current?.focus()
  }, [step])
  const [validation, setValidation] = useState<ValidateResult | null>(null)
  const [validationWarning, setValidationWarning] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const beginNamespacesRequest = useLatestRequest()
  const beginStreamsRequest = useLatestRequest()
  const beginSchemaRequest = useLatestRequest()
  const beginValidationRequest = useLatestRequest()

  const [connectionsLoaded, setConnectionsLoaded] = useState(false)
  const [connectorsLoaded, setConnectorsLoaded] = useState(false)

  const sourceConns = connections.filter((c) => c.role === 'source')
  const destConns = connections.filter((c) => c.role === 'destination')
  const destConn = connections.find((c) => c.id === destConnId)
  const destConnector = connectors.find((c) => c.role === 'destination' && c.name === destConn?.connector)
  const supportedRead = useMemo(() => sourceConnector?.supported_strategies ?? [], [sourceConnector])

  const readReason = (rs: string) => (supportedRead.includes(rs) ? null : `source doesn't support ${rs}`)
  const writeReason = (m: string) => {
    if (destConnector && !destConnector.supported_write_modes?.includes(m)) return `destination doesn't support ${m}`
    return options ? writeModeInvalidReason(m, readStrategy, options.constraints) : null
  }
  const deleteReason = (d: string) => {
    if (destConnector && !destConnector.supported_delete_strategies?.includes(d)) return `destination doesn't support ${d}`
    return options ? deleteStrategyInvalidReason(d, readStrategy, writeMode, options.constraints) : null
  }

  // The form only offers valid options, so a selection can be left pointing at one that has
  // since disappeared — move it to something still on offer. writeMode is a dependency
  // because delete handling narrows on it, so changing the write mode can retire the
  // selected delete strategy.
  useEffect(() => {
    if (!options) return
    if (writeReason(writeMode)) {
      const ok = options.write_modes.find((m) => !writeReason(m.value))
      // Deliberate: the correction depends on options that arrive asynchronously, so it
      // can't live only in the change handlers (see "Settled decisions" in CLAUDE.md).
      // eslint-disable-next-line react-hooks/set-state-in-effect
      if (ok) setWriteMode(ok.value)
    }
    if (deleteReason(deleteStrategy)) {
      const ok = options.delete_strategies.find((d) => !deleteReason(d.value))
      if (ok) setDeleteStrategy(ok.value)
    }
    // destConnector, not just destConnId: the connector only exists once the catalog has
    // loaded, which can be after the options, and the correction must run again then.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [readStrategy, destConnId, destConnector, writeMode, options])

  // selectSource moves the read strategy when the catalog is already loaded; a draft restored
  // before it arrives has no such moment, and would stay on a strategy the source rejects.
  useEffect(() => {
    if (supportedRead.length > 0 && !supportedRead.includes(readStrategy)) {
      // Deliberate, like the effect above: it depends on data that arrives asynchronously.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setReadStrategy(supportedRead[0])
    }
  }, [supportedRead, readStrategy])

  const readConfig = () => {
    const config: Record<string, string> = {}
    if (readStrategy === 'INCREMENTAL') config.cursor_column = cursorColumn
    if (chosenNamespace) config.namespace = chosenNamespace
    return Object.keys(config).length > 0 ? config : null
  }

  const next = () => {
    if (step === 1) {
      // Entering Schedule & review: suggest a name (until the user edits it) and clear the
      // previous validation; the effect below runs it again.
      if (!nameTouched && !name) setName(suggestName(stream, destConn?.name ?? ''))
      setValidation(null)
      setValidationWarning(null)
    }
    goTo(step + 1)
  }

  useEffect(() => {
    if (step !== 2) return
    // Latest wins: after Back, a change and Next, a slower answer for the old configuration
    // must not replace the new one's.
    const isCurrent = beginValidationRequest()
    api
      .validatePipeline({
        source_connection_id: sourceConnId,
        destination_connection_id: destConnId,
        read_strategy: readStrategy,
        write_mode: writeMode,
        delete_strategy: deleteStrategy,
        primary_key_columns: primaryKey,
        stream,
        read_config: readConfig(),
      })
      .then((v) => {
        if (isCurrent()) setValidation(v)
      })
      .catch(() => {
        if (isCurrent())
          setValidationWarning('Pre-flight validation could not run — the server will validate on create.')
      })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step])

  // Choices made for one source/table don't carry over to another: the primary key and
  // cursor name columns of the old table, and the new source may not support the read
  // strategy. Left in place they were submitted even though nothing showed them selected.
  const selectSource = async (id: string) => {
    setSourceConnId(id)
    setNamespace('')
    setNamespaces(null)
    setStream('')
    setColumns({})
    setStreams([])
    setTaken({})
    setPrimaryKey([])
    setCursorColumn('')
    const conn = connections.find((c) => c.id === id)
    const connector = connectors.find((c) => c.role === 'source' && c.name === conn?.connector)
    const supported = connector?.supported_strategies ?? []
    if (supported.length > 0 && !supported.includes(readStrategy)) setReadStrategy(supported[0])
    beginSchemaRequest()
    // A source with a level above its tables that the connection leaves open is asked for it
    // first: listing tables before it is chosen would show the wrong ones.
    if (connector?.namespace && !configuredValue(conn, connector.namespace.key)) {
      beginStreamsRequest()
      await loadNamespaces(id)
    } else {
      beginNamespacesRequest()
      await loadStreams(id)
    }
  }
  const selectNamespace = async (n: string) => {
    setNamespace(n)
    setStream('')
    setColumns({})
    setStreams([])
    setTaken({})
    setPrimaryKey([])
    setCursorColumn('')
    beginSchemaRequest()
    await loadStreams(sourceConnId, n)
  }
  const selectStream = async (s: string) => {
    setStream(s)
    setColumns({})
    setPrimaryKey([])
    setCursorColumn('')
    await loadColumns(sourceConnId, s, chosenNamespace || undefined)
  }
  async function loadNamespaces(id: string) {
    const isCurrent = beginNamespacesRequest()
    if (!id) return
    try {
      const { namespaces } = await api.listNamespaces(id)
      if (isCurrent()) setNamespaces(namespaces)
    } catch (e) {
      if (isCurrent()) setError(String(e))
    }
  }
  // A source picked after this one supersedes it, and a stream picked under it is stale.
  async function loadStreams(id: string, ns?: string) {
    const isCurrent = beginStreamsRequest()
    if (!id) return
    try {
      const { streams, pipelines } = await api.listStreams(id, ns)
      if (isCurrent()) {
        setStreams(streams)
        setTaken(pipelines ?? {})
      }
    } catch (e) {
      if (isCurrent()) setError(String(e))
    }
  }
  async function loadColumns(id: string, s: string, ns?: string) {
    const isCurrent = beginSchemaRequest()
    if (!id || !s) return
    try {
      const { columns } = await api.streamSchema(id, s, ns)
      if (isCurrent()) setColumns(columns)
    } catch (e) {
      if (isCurrent()) setError(String(e))
    }
  }

  useEffect(() => {
    api
      .listConnections()
      .then((c) => {
        setConnections(c)
        setConnectionsLoaded(true)
        // A restored draft can name a connection deleted since; drop it with what hung off it.
        if (draft.sourceConnId && !c.some((x) => x.id === draft.sourceConnId)) void selectSource('')
        if (draft.destConnId && !c.some((x) => x.id === draft.destConnId)) setDestConnId('')
      })
      .catch((e) => setError(loadFailed('connections', e)))
    api
      .catalogConnectors()
      .then((c) => {
        setConnectors(c)
        setConnectorsLoaded(true)
      })
      .catch((e) => setError(loadFailed('connectors', e)))
    api.catalogOptions().then(setOptions).catch((e) => setError(loadFailed('pipeline options', e)))
    // Mount only: the restore reads the draft as it was loaded, not later edits.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Restore what a reload cleared: the lists behind the saved choices. It waits for the
  // connections and the connector catalog because whether the source needs a schema chosen
  // first is only known from them — listing tables without one would show the default's.
  const restored = useRef(false)
  useEffect(() => {
    if (restored.current || !connectionsLoaded || !connectorsLoaded) return
    restored.current = true
    const id = draft.sourceConnId
    const conn = connections.find((c) => c.id === id)
    if (!id || !conn) return
    const info = connectors.find((c) => c.role === 'source' && c.name === conn.connector)?.namespace
    const open = Boolean(info) && !configuredValue(conn, info?.key ?? '')
    const ns = open ? draft.namespace || undefined : undefined
    if (open) void loadNamespaces(id)
    if (open && !ns) return
    void loadStreams(id, ns)
    if (draft.stream) void loadColumns(id, draft.stream, ns)
    // Once, from the draft as it was loaded.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connectionsLoaded, connectorsLoaded])

  const togglePk = (col: string) =>
    setPrimaryKey((pk) => (pk.includes(col) ? pk.filter((c) => c !== col) : [...pk, col]))

  // The first unmet requirement, in the order the step shows its fields, so a disabled button
  // says why (it went dim with no explanation).
  const blocker = (): string | null => {
    if (step === 0) {
      if (!sourceConnId) return 'Pick a source connection.'
      if (needsNamespace && !namespace)
        return `Pick a ${(namespaceInfo?.label ?? 'namespace').toLowerCase()}.`
      if (!stream) return 'Pick a table.'
      if (!destConnId) return 'Pick a destination connection.'
      return null
    }
    if (step === 1) {
      const read = readReason(readStrategy)
      if (read) return `Pick another read strategy: ${read}.`
      if (readStrategy === 'INCREMENTAL' && !Object.hasOwn(columns, cursorColumn))
        return 'Pick a cursor column for INCREMENTAL.'
      const write = writeReason(writeMode)
      if (write) return `Pick another write mode: ${write}.`
      const del = deleteReason(deleteStrategy)
      if (del) return `Pick another delete handling: ${del}.`
      if (primaryKey.length === 0) return 'Pick at least one primary-key column.'
      if (!primaryKey.every((c) => Object.hasOwn(columns, c))) return 'Pick primary-key columns from this table.'
      return null
    }
    return name.trim() ? null : 'Give the pipeline a name.'
  }
  const why = blocker()

  const doCreate = async () => {
    setError(null)
    try {
      await api.createPipeline({
        name: name.trim(),
        source_connection_id: sourceConnId,
        destination_connection_id: destConnId,
        stream,
        read_strategy: readStrategy,
        write_mode: writeMode,
        delete_strategy: deleteStrategy,
        primary_key_columns: primaryKey,
        read_config: readConfig(),
        schedule_type: scheduleType,
        schedule_config: buildScheduleConfig(scheduleType, {
          intervalSeconds,
          slaSeconds,
          minIntervalSeconds,
        }),
      })
      clearDraft()
      onDone()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to create pipeline')
    }
  }

  return (
    <div className="card form wizard">
      <div className="steps-head">
        <h2 ref={heading} tabIndex={-1}>
          {STEPS[step]}
        </h2>
        <span className="crumb">
          {stream && `${sourceConn?.name ?? '…'} · ${stream} → ${destConn?.name ?? '…'} · `}step {step + 1}/
          {STEPS.length}
        </span>
      </div>
      {error && <p className="error">{error}</p>}
      {connectionsLoaded && (sourceConns.length === 0 || destConns.length === 0) && (
        <p className="muted">
          A pipeline needs a source and a destination connection.{' '}
          <Link to="/connections/new?from=wizard">Add a connection</Link> first.
        </p>
      )}

      {step === 0 && (
        <RouteStep
          sourceConns={sourceConns}
          destConns={destConns}
          sourceConnId={sourceConnId}
          destConnId={destConnId}
          namespaceLabel={namespaceInfo?.label}
          namespace={configuredNamespace || namespace}
          namespaceLocked={Boolean(configuredNamespace)}
          namespaces={namespaces}
          stream={stream}
          streams={streams}
          taken={taken}
          columns={columns}
          onSelectSource={(id) => void selectSource(id)}
          onSelectNamespace={(n) => void selectNamespace(n)}
          onSelectStream={(s) => void selectStream(s)}
          onSelectDest={setDestConnId}
        />
      )}
      {step === 1 && options && (
        <BehaviorStep
          options={options}
          readStrategy={readStrategy}
          writeMode={writeMode}
          deleteStrategy={deleteStrategy}
          cursorColumn={cursorColumn}
          columns={columns}
          primaryKey={primaryKey}
          readReason={readReason}
          writeReason={writeReason}
          deleteReason={deleteReason}
          onRead={setReadStrategy}
          onWrite={setWriteMode}
          onDelete={setDeleteStrategy}
          onCursor={setCursorColumn}
          onTogglePk={togglePk}
          cdcPrerequisites={sourceConnector?.cdc_prerequisites}
        />
      )}
      {step === 2 && options && (
        <ScheduleStep
          options={options}
          scheduleType={scheduleType}
          intervalSeconds={intervalSeconds}
          slaSeconds={slaSeconds}
          minIntervalSeconds={minIntervalSeconds}
          name={name}
          sourceConn={sourceConn}
          destConn={destConn}
          stream={stream}
          readStrategy={readStrategy}
          writeMode={writeMode}
          deleteStrategy={deleteStrategy}
          primaryKey={primaryKey}
          validation={validation}
          validationWarning={validationWarning}
          onScheduleType={setScheduleType}
          onInterval={setIntervalSeconds}
          onSla={setSlaSeconds}
          onMinInterval={setMinIntervalSeconds}
          onName={(v) => {
            setNameTouched(true)
            setName(v)
          }}
        />
      )}

      <div className="actions">
        {step > 0 && (
          <button type="button" className="link" onClick={() => goTo(step - 1)}>
            Back
          </button>
        )}
        {step < STEPS.length - 1 ? (
          <button type="button" disabled={Boolean(why)} aria-describedby={why ? 'wizard-why' : undefined} onClick={next}>
            Next
          </button>
        ) : (
          <button
            type="button"
            disabled={Boolean(why)}
            aria-describedby={why ? 'wizard-why' : undefined}
            onClick={() => void doCreate()}
          >
            Create pipeline
          </button>
        )}
        <button
          type="button"
          className="link"
          onClick={() => {
            clearDraft()
            onCancel()
          }}
        >
          Cancel
        </button>
      </div>
      {why && (
        <p id="wizard-why" className="muted small wizard-why">
          {why}
        </p>
      )}
    </div>
  )
}
