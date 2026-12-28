import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useCan } from '../auth/permissions'
import { useAuth } from '../auth/AuthContext'
import { Link, useSearchParams } from 'react-router-dom'
import {
  api,
  type CatalogOptions,
  type Connection,
  type ConnectorCatalogEntry,
  type ValidateResult,
  type ReadOptions,
  type UniqueKey,
} from '../api/client'
import {
  deleteReasonOf,
  noRowCapOf,
  optionsMissing,
  readReasonOf,
  useBehaviorCorrection,
  writeReasonOf,
} from './behavior'
import { nameLimit } from '../lib/bytes'
import { placeText, routeEndText } from '../lib/target'
import { suggestName } from '../lib/schedule'
import RouteStep from './RouteStep'
import {
  createBody,
  defaultTargetTable,
  pipelineSpec,
  readConfigOf,
  targetConfigOf,
  targetTableProblem,
  writerOf,
  type TargetContext,
  type WrittenTarget,
} from './route'
import BehaviorStep from './BehaviorStep'
import KeyStep from './KeyStep'
import { keyMarkOf, OVERRIDE_KEY, ROW_CAP_NEEDS_KEY, sameKey, unverifiedKey } from '../lib/key'
import { describeReadOptions, readOptionProblem, shownReadOptions } from './readOptions'
import ScheduleStep from './ScheduleStep'
import {
  DEFAULT_MAX_RETRIES,
  DEFAULT_RETRY_DELAY_SECONDS,
  ROW_CAP_REFUSED,
  buildScheduleConfig,
  defaultTimed,
  timedProblem,
  retryProblem,
} from '../lib/schedule'
import type { TimedSchedule } from '../lib/schedule'
import { useLatestRequest } from '../lib/latest'
import { useInvalidFields } from '../lib/invalidFields'
import { errorMessage, loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { clearDraft, draftOwner, loadDraft, saveDraft } from './draft'
import { columnsChoice, copiedColumns, toggled } from '../lib/columns'
import { CheckIcon } from '../components/ActionIcons'
import ErrorText from '../components/ErrorText'
import BusyLabel from '../components/BusyLabel'
import { describeTargetOptions, shownTargetOptions, type TargetOptions } from '../lib/targetOptions'

// No source picked yet: one array, so the effect that reads it doesn't run on every render.
const NO_STRATEGIES: string[] = []

const STEPS = ['Route', 'Columns & key', 'Behavior', 'Schedule & review']

type SchemaState = 'none' | 'loading' | 'loaded' | 'failed'

// The namespace a connection fixes, as the server says it (`namespace`): never read from its
// `config`, which the API owes nobody who may use a connection but not edit it. A connector's
// source and destination name the setting alike, so one answer serves both ends.
function fixedNamespace(conn: Connection | undefined): string {
  return conn?.namespace ?? ''
}

// What a source says of a table's keys (the schema answer's `unique_keys` and `view`); before it
// answers, and for a source that declares none, nothing.
const NO_KEYS: { keys: UniqueKey[] | null; view: boolean; notNull: string[] } = {
  keys: null,
  view: false,
  notNull: [],
}

export default function Wizard({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const can = useCan()
  // The route only renders for someone signed in.
  // A draft is for one person in one organization: its connections are that organization's.
  const owner = draftOwner(useAuth().user)
  const [draft] = useState(() => loadDraft(owner))
  const [params, setParams] = useSearchParams()
  const heading = useRef<HTMLHeadingElement>(null)
  const [connections, setConnections] = useState<Connection[]>([])
  const [connectors, setConnectors] = useState<ConnectorCatalogEntry[]>([])
  const [options, setOptions] = useState<CatalogOptions | null>(null)

  const [sourceConnId, setSourceConnId] = useState(draft.sourceConnId ?? '')
  const [namespace, setNamespace] = useState(draft.namespace ?? '')
  const [namespaces, setNamespaces] = useState<string[] | null>(null)
  const [stream, setStream] = useState(draft.stream ?? '')
  const [streams, setStreams] = useState<string[] | null>(null)
  const [taken, setTaken] = useState<Record<string, { id: string; name: string }>>({})
  const [columns, setColumns] = useState<Record<string, string>>({})
  // Whether the table's columns have been read: `columns` is {} while they load, when the read
  // failed and when the table has none, and those are three different things to say and to do.
  const [schemaState, setSchemaState] = useState<SchemaState>(draft.stream ? 'loading' : 'none')
  // How the source reads the stream (a folder's file format and CSV settings), for a source
  // that takes such settings: what the user changed is state; the rest is the server's answer,
  // the settings the shown columns were read with.
  const [readOptionsEdit, setReadOptionsEdit] = useState<ReadOptions>(draft.readOptions ?? {})
  const [readOptionsRead, setReadOptionsRead] = useState<ReadOptions | null>(
    draft.readOptionsRead && Object.keys(draft.readOptionsRead).length > 0 ? draft.readOptionsRead : null,
  )
  const [readStrategy, setReadStrategy] = useState(draft.readStrategy ?? 'FULL_LOAD')
  const [cursorColumn, setCursorColumn] = useState(draft.cursorColumn ?? '')
  const [destConnId, setDestConnId] = useState(draft.destConnId ?? '')
  // What the user typed for where to write; empty means the default derived from the route.
  const [destNsEdit, setDestNsEdit] = useState(draft.destNamespace ?? '')
  // The table's name is null until it is typed in: an emptied field is the user's, and stays
  // empty. Read as "the default", the last character deleted brought the default back under the
  // caret, and typing a new name went on the end of it.
  const [destTableEdit, setDestTableEdit] = useState<string | null>(draft.destTable ?? null)
  const [targetOptionsEdit, setTargetOptionsEdit] = useState<TargetOptions>(draft.targetOptions ?? {})
  const [destNamespaces, setDestNamespaces] = useState<string[] | null>(null)
  const [targets, setTargets] = useState<WrittenTarget[]>([])
  const [creatingNs, setCreatingNs] = useState(false)
  const [createNsError, setCreateNsError] = useState<string | null>(null)
  const [writeMode, setWriteMode] = useState(draft.writeMode ?? 'MERGE')
  const [deleteStrategy, setDeleteStrategy] = useState(draft.deleteStrategy ?? 'IGNORE')
  const [typeChange, setTypeChange] = useState(draft.typeChange ?? 'STOP')
  const [lineage, setLineage] = useState<string[]>(draft.lineage ?? [])
  // What the user ticked, for a key of their own. A source that declares keys (#580) offers them
  // to choose from, the first by default, and a key of the user's own in their place only to
  // someone who may override one; with none declared, the ticks are the key. Any other source's
  // own key, when it has one, wins and cannot be edited.
  const [pkEdit, setPkEdit] = useState<string[]>(draft.primaryKey ?? [])
  const [sourceKey, setSourceKey] = useState<string[]>([])
  const [declared, setDeclared] = useState(NO_KEYS)
  // The declared key chosen, by its columns, or 'own'; null: the first one declared.
  const [keyChoice, setKeyChoice] = useState<string[] | 'own' | null>(
    draft.keyOwn ? 'own' : draft.primaryKey?.length ? draft.primaryKey : null,
  )
  const uniqueKeys = declared.keys
  const mayOverride = can(OVERRIDE_KEY)
  const ownKey =
    uniqueKeys !== null
      ? uniqueKeys.length === 0 || (keyChoice === 'own' && mayOverride)
      : sourceKey.length === 0
  const chosenKey =
    uniqueKeys === null || ownKey
      ? -1
      : Math.max(
          0,
          uniqueKeys.findIndex((k) => Array.isArray(keyChoice) && sameKey(k.columns, keyChoice)),
        )
  const primaryKey = ownKey ? pkEdit : uniqueKeys ? uniqueKeys[chosenKey].columns : sourceKey
  // Whether the source can prove the key unique, and the user's acceptance when it can't, which
  // holds for these very columns.
  const keyKind = unverifiedKey(primaryKey, uniqueKeys, declared.notNull)
  const keyMark = keyMarkOf(keyKind, primaryKey, [sourceConnId, namespace, stream])
  const [keyAcceptedFor, setKeyAcceptedFor] = useState<string | null>(null)
  const keyAccepted = keyKind !== null && keyAcceptedFor === keyMark
  // The only columns the source can follow (a folder of files, by when each changed); null: any.
  // With just one, it is the cursor.
  const [cursorColumns, setCursorColumns] = useState<string[] | null>(null)
  // The table can't be read by CDC though its source can (a folder that isn't a Delta table).
  const [noCdc, setNoCdc] = useState(false)
  const [columnsSampled, setColumnsSampled] = useState(false)
  const cursorChoices = cursorColumns ?? Object.keys(columns)
  const cursor = cursorColumn || (cursorColumns?.length === 1 ? cursorColumns[0] : '')
  // The columns the user unticked (#210); the key and the cursor are copied whatever this holds.
  const [leftOutEdit, setLeftOutEdit] = useState<string[]>(draft.leftOut ?? [])
  const alwaysCopied = [...primaryKey, ...(readStrategy === 'INCREMENTAL' && cursor ? [cursor] : [])]
  const columnNames = Object.keys(columns)
  const [scheduleType, setScheduleType] = useState(draft.scheduleType ?? 'FIXED_INTERVAL')
  const [intervalSeconds, setIntervalSeconds] = useState(draft.intervalSeconds ?? 900)
  const [slaSeconds, setSlaSeconds] = useState(draft.slaSeconds ?? 3600)
  const [minIntervalSeconds, setMinIntervalSeconds] = useState(draft.minIntervalSeconds ?? 60)
  const [timed, setTimed] = useState<TimedSchedule>(() => ({
    ...defaultTimed(),
    ...(draft.times && { times: draft.times }),
    ...(draft.timeZone && { timeZone: draft.timeZone }),
    ...(draft.days && { days: draft.days }),
  }))
  const [runTimeoutSeconds, setRunTimeoutSeconds] = useState<number | null>(draft.runTimeoutSeconds ?? null)
  const [maxRowsPerRun, setMaxRowsPerRun] = useState<number | null>(draft.maxRowsPerRun ?? null)
  const [maxRetries, setMaxRetries] = useState(draft.maxRetries ?? DEFAULT_MAX_RETRIES)
  const [retryDelaySeconds, setRetryDelaySeconds] = useState(
    draft.retryDelaySeconds ?? DEFAULT_RETRY_DELAY_SECONDS,
  )
  // The cap's field holds text that isn't a cap; `maxRowsPerRun` is then what it held before.
  const [invalidField, reportInvalid] = useInvalidFields()
  const [rowCapInvalid, setRowCapInvalid] = useState(false)
  // What the user typed. The suggestion below is derived from the route, so it follows it.
  const [nameEdit, setNameEdit] = useState(draft.name ?? '')
  const [nameTouched, setNameTouched] = useState(draft.nameTouched ?? false)

  useEffect(() => {
    saveDraft(
      {
        sourceConnId,
        namespace,
        stream,
        readOptions: readOptionsEdit,
        readOptionsRead: readOptionsRead ?? {},
        destConnId,
        destNamespace: destNsEdit,
        destTable: destTableEdit,
        targetOptions: targetOptionsEdit,
        readStrategy,
        cursorColumn,
        writeMode,
        deleteStrategy,
        typeChange,
        lineage,
        primaryKey,
        keyOwn: keyChoice === 'own',
        leftOut: leftOutEdit,
        scheduleType,
        intervalSeconds,
        slaSeconds,
        minIntervalSeconds,
        times: timed.times,
        timeZone: timed.timeZone,
        days: timed.days,
        runTimeoutSeconds,
        maxRowsPerRun,
        maxRetries,
        retryDelaySeconds,
        name: nameEdit,
        nameTouched,
      },
      owner,
    )
  }, [
    sourceConnId,
    namespace,
    stream,
    readOptionsEdit,
    readOptionsRead,
    destConnId,
    destNsEdit,
    destTableEdit,
    targetOptionsEdit,
    readStrategy,
    cursorColumn,
    leftOutEdit,
    writeMode,
    deleteStrategy,
    typeChange,
    lineage,
    primaryKey,
    keyChoice,
    scheduleType,
    intervalSeconds,
    slaSeconds,
    minIntervalSeconds,
    timed,
    runTimeoutSeconds,
    maxRowsPerRun,
    maxRetries,
    retryDelaySeconds,
    nameEdit,
    nameTouched,
    owner,
  ])

  // The step lives in the URL (?step=2) so a reload, Back/Forward and a trip out to add a
  // connection return to it. A URL can name a step the draft hasn't reached — a stale link,
  // or a draft another tab cleared — so it is capped at the first incomplete step.
  // Only an integer names a step: 2.5 gave a fractional index that matched no step, and the
  // page was an empty card.
  const sourceConn = connections.find((c) => c.id === sourceConnId)
  const sourceConnector = connectors.find((c) => c.role === 'source' && c.name === sourceConn?.connector)
  // Only an INCREMENTAL read is capped; a cap left from before a change of strategy isn't sent.
  // Not with a key the source can't prove (validation.validate_key_acceptance): the field is
  // then not shown, and a cap typed before the key was chosen is not sent.
  // Nor for a source that can't stop at a row count (noRowCapOf).
  const noRowCap = keyKind !== null ? ROW_CAP_NEEDS_KEY : noRowCapOf(sourceConnector)
  const rowCap = readStrategy === 'INCREMENTAL' && !noRowCap ? maxRowsPerRun : null
  const namespaceInfo = sourceConnector?.namespace
  const configuredNamespace = namespaceInfo ? fixedNamespace(sourceConn) : ''
  const needsNamespace = Boolean(namespaceInfo) && !configuredNamespace
  // What the pipeline carries: only a choice the connection did not already make for it.
  const chosenNamespace = needsNamespace ? namespace : ''
  const readSchema = sourceConnector?.read_schema ?? null
  const readOptions =
    readSchema && stream
      ? shownReadOptions(readSchema, { ...(readOptionsRead ?? {}), ...readOptionsEdit })
      : null
  const readProblem = readSchema && readOptions ? readOptionProblem(readSchema, readOptions) : null
  // Blob Storage's payload mode reads each JSON row whole into one column: nothing to leave out.
  const wholeJson = readOptions?.json_columns === 'payload'
  const copied = copiedColumns(columnNames, leftOutEdit, alwaysCopied)
  const columnsSent = wholeJson ? undefined : columnsChoice(columnNames, leftOutEdit, alwaysCopied)

  const destConn = connections.find((c) => c.id === destConnId)
  const destConnector = connectors.find((c) => c.role === 'destination' && c.name === destConn?.connector)

  // Where the pipeline writes, from what the destination declares (nothing here names a
  // schema: the destination's own word and settings come through its catalog entry). Only what
  // the user typed is state; the rest is derived, so changing the route needs no resetting
  // effect and a default can never be stale.
  const targetSchema = destConnector?.target_schema
  const destNsInfo = destConnector?.namespace
  const destFixedNs = destNsInfo ? fixedNamespace(destConn) : ''
  const hasTarget = Boolean(targetSchema)
  const sourceNamespace = configuredNamespace || namespace || namespaceInfo?.default || ''
  const defaultOf = (key: string) => {
    const from = targetSchema?.properties?.[key]?.['x-default-from']
    return from === 'source.namespace' ? sourceNamespace : from === 'source.stream' ? stream : ''
  }
  const targetNamespace = destNsInfo
    ? destFixedNs || destNsEdit || defaultOf('namespace') || destNsInfo.default || ''
    : ''
  // Named as the destination writes names (Snowflake's upper snake case), as the engine's
  // default_table does.
  const targetOptions = shownTargetOptions(targetSchema, targetOptionsEdit)
  const destNoun = (destNsInfo?.label ?? '').toLowerCase()
  const limit = nameLimit(destConnector)
  // Both ends can be one database (one connection that is both, or two that reach it, by the
  // server's database_key); there the default target is the table read. Names are compared as
  // the destination's database compares them: SQL Server takes dbo.Orders and DBO.orders for one
  // table (the catalog's names_ignore_case), so the server refuses both.
  const targetContext: TargetContext = {
    schema: targetSchema,
    options: targetOptions,
    namespace: targetNamespace,
    sourceNamespace,
    ignoreCase: Boolean(destConnector?.names_ignore_case),
    sameDatabase: Boolean(sourceConn && destConn) && sourceConn?.database_key === destConn?.database_key,
    written: targets,
    limit,
    separator: destNsInfo?.separator,
    noun: destNoun,
  }
  // A default that another pipeline already writes, or that is the source table itself, gets the
  // source's namespace in front of it, if that is free; a typed name is the user's call and is
  // only reported.
  const targetTable = destTableEdit ?? defaultTargetTable(targetContext, stream)
  const takenBy = hasTarget ? writerOf(targetContext, targetTable.trim()) : null
  // Exactly, as pre-flight and the run check it: only the collision checks fold case, where
  // folding can only refuse a place, never pass a schema the database doesn't have.
  const nsMissing = Boolean(
    destNsInfo?.creatable && destNamespaces && targetNamespace && !destNamespaces.includes(targetNamespace),
  )
  const targetProblem = (): string | null => {
    if (!hasTarget || !destConnId) return null
    if (destNsInfo && !targetNamespace) return `Pick a ${destNoun}.`
    // Checked before "missing": a name the destination can't hold can't be created either.
    if (limit && limit.size(targetNamespace) > limit.max)
      return `The ${destNoun} name is ${limit.size(targetNamespace)} ${limit.unit}; the destination allows ${limit.max}.`
    if (nsMissing) return `Create ${destNoun} '${targetNamespace}' or pick another.`
    return targetTableProblem(targetContext, stream, targetTable)
  }
  const targetConfig = () => targetConfigOf(targetContext, targetTable, Boolean(destFixedNs))

  // The route: connection, then the namespace and table inside it (components/RouteLabel).
  const sourcePlace = placeText(configuredNamespace || namespace, stream, namespaceInfo?.separator)
  const fromEnd = { connection: sourceConn?.name ?? '…', place: sourcePlace }
  const toEnd = {
    connection: destConn?.name ?? '…',
    place: hasTarget ? placeText(targetNamespace, targetTable, destNsInfo?.separator) : null,
  }

  // Qualified, so same-named tables from two namespaces don't suggest the same name. Derived
  // from the route, so changing the source or destination before saving updates it; a name the
  // user typed is kept.
  const suggestedName = stream ? suggestName(sourcePlace, destConn?.name ?? '') : ''
  const name = nameTouched ? nameEdit : suggestedName

  const rawStep = params.get('step')
  const requestedStep = Number(rawStep)
  const requested = Math.min(
    Math.max((Number.isInteger(requestedStep) ? requestedStep : 1) - 1, 0),
    STEPS.length - 1,
  )
  const reachable =
    !sourceConnId ||
    (needsNamespace && !namespace) ||
    !stream ||
    readProblem ||
    !destConnId ||
    targetProblem()
      ? 0
      : primaryKey.length === 0 || (keyKind !== null && !keyAccepted)
        ? 1
        : readStrategy === 'INCREMENTAL' && !cursor
          ? 2
          : 3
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
  // A pre-flight answer is kept with the request it answers, and shown only while that is still
  // what would be sent.
  const [preflight, setPreflight] = useState<{
    key: string
    result: ValidateResult | null
    warning: string | null
  } | null>(null)
  // A slot per request: sharing one, a failed table list stayed above every step after another
  // source was picked, and hid "Loading tables…" for the one that worked.
  const [error, setErrorFor, errors] = useErrorSlots()
  const beginNamespacesRequest = useLatestRequest()
  const beginDestRequest = useLatestRequest()
  const beginCreateNsRequest = useLatestRequest()
  const beginStreamsRequest = useLatestRequest()
  const beginSchemaRequest = useLatestRequest()
  const beginValidationRequest = useLatestRequest()

  const [connectionsLoaded, setConnectionsLoaded] = useState(false)
  const [connectorsLoaded, setConnectorsLoaded] = useState(false)

  // A connection that is both is offered on each side.
  const sourceConns = connections.filter((c) => c.roles.includes('source'))
  const destConns = connections.filter((c) => c.roles.includes('destination'))
  // Stable without a memo: the catalog entry's own array, or the one empty array.
  const supportedRead = sourceConnector?.supported_strategies ?? NO_STRATEGIES

  // No cursor columns at all: the table can't be followed (a Delta table with no column
  // that orders).
  const noIncremental = cursorColumns?.length === 0
  const limits = { noCdc, noIncremental, unverifiedKey: keyKind !== null }
  const readReason = (rs: string) => readReasonOf(supportedRead, limits, rs)
  const writeReason = (m: string) => writeReasonOf(destConnector, options, readStrategy, m)
  const deleteReason = (d: string) =>
    deleteReasonOf(destConnector, options, readStrategy, writeMode, d, sourceConnector)

  useBehaviorCorrection({
    options,
    supportedRead,
    limits,
    dest: destConnector,
    source: sourceConnector,
    destConnId,
    readStrategy,
    writeMode,
    deleteStrategy,
    onRead: setReadStrategy,
    onWrite: setWriteMode,
    onDelete: setDeleteStrategy,
  })

  const readConfig = () =>
    readConfigOf({
      readStrategy,
      cursor,
      namespace: chosenNamespace,
      options: readOptions,
      columns: columnsSent,
    })

  const next = () => {
    if (step === 2) {
      // Entering Schedule & review: clear the previous validation; the effect below runs it again.
      setPreflight(null)
    }
    goTo(step + 1)
  }

  // Everything pre-flight sends is derived from the catalog and the table's columns; on a reload
  // at this step neither had arrived, and it checked a pipeline with the default namespace and
  // target and no column list, then never ran again.
  const preflightReady = step === 3 && connectionsLoaded && connectorsLoaded && schemaState === 'loaded'
  const spec = () =>
    pipelineSpec({
      sourceConnId,
      destConnId,
      stream,
      readStrategy,
      writeMode,
      deleteStrategy,
      primaryKey,
      unverifiedKey: keyAccepted ? keyKind : null,
      readConfig: readConfig(),
      targetConfig: targetConfig(),
      lineage,
      rowCap,
    })
  const preflightBody = preflightReady ? spec() : null
  // What it sends can still change on this step: the pipelines already writing the destination
  // arrive apart from the columns and move the default target, and a strategy auto-corrects. An
  // answer for the earlier request is then not shown, and the new one is asked.
  const preflightKey = preflightBody && JSON.stringify(preflightBody)
  useEffect(() => {
    if (!preflightBody || !preflightKey) return
    const key = preflightKey
    // Latest wins: a slower answer for an earlier configuration must not replace the new one's.
    const isCurrent = beginValidationRequest()
    api
      .validatePipeline(preflightBody)
      .then((result) => {
        if (isCurrent()) setPreflight({ key, result, warning: null })
      })
      .catch(() => {
        if (isCurrent())
          setPreflight({
            key,
            result: null,
            warning: 'Pre-flight validation could not run — the server will validate on create.',
          })
      })
    // `preflightKey` is `preflightBody` as text: the body is a new object on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [preflightKey])
  const answered = preflight !== null && preflight.key === preflightKey ? preflight : null
  const validation = answered?.result ?? null
  const validationWarning = answered?.warning ?? null
  // What the destination would hold less of (#264), and whether the user accepted it for this
  // very request: a change to what pre-flight is asked about asks again.
  const dataLoss = validation?.data_loss ?? []
  // Accepted for this request and this very list: a second answer to the same request (Back, then
  // Next) can name more, which nobody has seen.
  const lossKey = preflightKey !== null ? `${preflightKey}\u0000${JSON.stringify(dataLoss)}` : null
  const [lossAcceptedFor, setLossAcceptedFor] = useState<string | null>(null)
  const lossAccepted = lossKey !== null && lossAcceptedFor === lossKey

  // Choices made for one source/table don't carry over to another: the primary key and
  // cursor name columns of the old table, and the new source may not support the read
  // strategy. Left in place they were submitted even though nothing showed them selected.
  const selectSource = async (id: string) => {
    setSourceConnId(id)
    resetTargetEdits()
    setNamespace('')
    setNamespaces(null)
    setStream('')
    setColumns({})
    setSchemaState('none')
    setStreams(null)
    setTaken({})
    setPkEdit([])
    setLeftOutEdit([])
    setSourceKey([])
    setDeclared(NO_KEYS)
    setKeyChoice(null)
    setCursorColumns(null)
    setNoCdc(false)
    setCursorColumn('')
    resetReadOptions()
    const conn = connections.find((c) => c.id === id)
    const connector = connectors.find((c) => c.role === 'source' && c.name === conn?.connector)
    const supported = connector?.supported_strategies ?? []
    if (supported.length > 0 && !supported.includes(readStrategy)) setReadStrategy(supported[0])
    beginSchemaRequest()
    // What failed for the source before says nothing about this one.
    for (const slot of ['namespaces', 'streams', 'schema']) setErrorFor(slot, null)
    // A source with a level above its tables that the connection leaves open is asked for it
    // first: listing tables before it is chosen would show the wrong ones.
    if (connector?.namespace && !fixedNamespace(conn)) {
      beginStreamsRequest()
      await loadNamespaces(id)
    } else {
      beginNamespacesRequest()
      await loadStreams(id)
    }
  }
  // The defaults come from the route, so what was typed against the old one no longer applies.
  const resetTargetEdits = () => {
    setDestNsEdit('')
    setDestTableEdit(null)
  }
  const selectDest = (id: string) => {
    setDestConnId(id)
    resetTargetEdits()
    // The destination's own choices (Snowflake's names) are its alone: another starts at its defaults.
    setTargetOptionsEdit({})
    setDestNamespaces(null)
    setTargets([])
    setCreateNsError(null)
    // A create still out belongs to the destination left: its answer is dropped, so nothing else
    // would say it is over.
    setCreatingNs(false)
    beginCreateNsRequest()
    const conn = connections.find((c) => c.id === id)
    void loadDestination(
      conn,
      connectors.find((c) => c.role === 'destination' && c.name === conn?.connector),
    )
  }
  async function loadDestination(conn: Connection | undefined, connector: ConnectorCatalogEntry | undefined) {
    const isCurrent = beginDestRequest()
    setErrorFor('destination', null)
    if (!conn) return
    const ns = connector?.namespace
    // The pipelines already writing here come from the control plane, never the destination:
    // asked for on their own, so a destination that can't be reached doesn't hide them.
    const loads: Promise<void>[] = []
    if (connector?.target_schema)
      loads.push(
        api.listTargets(conn.id).then(({ targets }) => {
          if (isCurrent()) setTargets(targets)
        }),
      )
    // A namespace the connection fixes, on a destination that can't create one, is the only
    // choice: listing them would only be a request that can fail.
    if (ns && (ns.creatable || !fixedNamespace(conn)))
      loads.push(
        api.listNamespaces(conn.id, 'destination').then(({ namespaces }) => {
          if (isCurrent()) setDestNamespaces(namespaces)
        }),
      )
    for (const result of await Promise.allSettled(loads))
      if (result.status === 'rejected' && isCurrent()) setErrorFor('destination', errorMessage(result.reason))
  }
  // Creating a namespace is deliberate and happens here, never in a run: the run would only
  // fail on a missing one.
  // Says whether it worked, so the step can confirm it; a failure is shown through createNsError.
  const createDestNamespace = async (name: string): Promise<boolean> => {
    const isCurrent = beginCreateNsRequest()
    setCreatingNs(true)
    setCreateNsError(null)
    try {
      const { namespaces } = await api.createNamespace(destConnId, name)
      if (!isCurrent()) return false
      setDestNamespaces(namespaces)
      setDestNsEdit(name)
      return true
    } catch (e) {
      if (isCurrent()) setCreateNsError(errorMessage(e))
    } finally {
      if (isCurrent()) setCreatingNs(false)
    }
    return false
  }
  const selectNamespace = async (n: string) => {
    setNamespace(n)
    resetTargetEdits()
    setStream('')
    setColumns({})
    setSchemaState('none')
    setStreams(null)
    setTaken({})
    setPkEdit([])
    setLeftOutEdit([])
    setSourceKey([])
    setDeclared(NO_KEYS)
    setKeyChoice(null)
    setCursorColumns(null)
    setNoCdc(false)
    setCursorColumn('')
    resetReadOptions()
    beginSchemaRequest()
    setErrorFor('schema', null)
    await loadStreams(sourceConnId, n)
  }
  const selectStream = async (s: string) => {
    setStream(s)
    resetTargetEdits()
    setColumns({})
    setPkEdit([])
    setLeftOutEdit([])
    setSourceKey([])
    setDeclared(NO_KEYS)
    setKeyChoice(null)
    setCursorColumns(null)
    setNoCdc(false)
    setCursorColumn('')
    resetReadOptions()
    await loadColumns(sourceConnId, s, chosenNamespace || undefined)
  }
  // Another folder holds other files: its settings start from what the server finds there.
  const resetReadOptions = () => {
    setReadOptionsEdit({})
    setReadOptionsRead(null)
  }
  // The settings decide the columns, so the key and cursor picked under the old ones go, as
  // they do when the table changes; an x-editable one (how new files are found) decides none.
  const changeReadOption = async (key: string, value: string | boolean | number) => {
    if (!readSchema) return
    const edits = { ...readOptionsEdit, [key]: value }
    setReadOptionsEdit(edits)
    // Unless the columns weren't read for what another setting still needed: this may be the one.
    if (readSchema.properties?.[key]?.['x-editable'] && schemaState !== 'none') return
    setColumns({})
    setPkEdit([])
    setLeftOutEdit([])
    setSourceKey([])
    setDeclared(NO_KEYS)
    setKeyChoice(null)
    setCursorColumns(null)
    setNoCdc(false)
    setCursorColumn('')
    const shown = shownReadOptions(readSchema, { ...(readOptionsRead ?? {}), ...edits })
    await loadColumns(sourceConnId, stream, chosenNamespace || undefined, shown)
  }
  async function loadNamespaces(id: string) {
    const isCurrent = beginNamespacesRequest()
    setErrorFor('namespaces', null)
    if (!id) return
    try {
      const { namespaces } = await api.listNamespaces(id, 'source')
      if (isCurrent()) setNamespaces(namespaces)
    } catch (e) {
      if (isCurrent()) setErrorFor('namespaces', errorMessage(e))
    }
  }
  // A source picked after this one supersedes it, and a stream picked under it is stale.
  async function loadStreams(id: string, ns?: string) {
    const isCurrent = beginStreamsRequest()
    setErrorFor('streams', null)
    if (!id) return
    // Folders are asked for a level at a time, when their picker opens (loadFolders).
    const connector = connections.find((c) => c.id === id)?.connector
    if (connectors.find((c) => c.role === 'source' && c.name === connector)?.browsable_streams) return
    try {
      const { streams, pipelines } = await api.listStreams(id, ns)
      if (isCurrent()) {
        setStreams(streams)
        setTaken(pipelines)
      }
    } catch (e) {
      if (isCurrent()) setErrorFor('streams', errorMessage(e))
    }
  }
  // The answer also names the folders pipelines already read, as a table list's does.
  const loadFolders = async (under: string, search: string) => {
    const isCurrent = beginStreamsRequest()
    const found = await api.listStreamFolders(sourceConnId, chosenNamespace || undefined, under, search)
    if (isCurrent()) setTaken(found.pipelines)
    return found
  }
  async function loadColumns(id: string, s: string, ns?: string, settings?: ReadOptions) {
    const isCurrent = beginSchemaRequest()
    setErrorFor('schema', null)
    if (!id || !s) return
    // Settings that still need something are not read with: the step says what.
    if (readSchema && settings && readOptionProblem(readSchema, settings)) {
      setSchemaState('none')
      return
    }
    setSchemaState('loading')
    try {
      const {
        columns,
        not_null,
        primary_key,
        unique_keys,
        view,
        cursor_columns,
        read_options,
        sampled,
        cdc,
      } = await api.streamSchema(id, s, ns, settings)
      if (isCurrent()) {
        setColumns(columns)
        setSourceKey(primary_key)
        setDeclared({ keys: unique_keys ?? null, view: view ?? false, notNull: not_null })
        setCursorColumns(cursor_columns ?? null)
        setNoCdc(cdc === false)
        setReadOptionsRead(read_options ?? null)
        setColumnsSampled(sampled ?? false)
        setSchemaState('loaded')
      }
    } catch (e) {
      if (isCurrent()) {
        setSchemaState('failed')
        setErrorFor('schema', errorMessage(e))
      }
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
      .catch((e) => setErrorFor('connections', loadFailed('connections', e)))
    api
      .catalogConnectors()
      .then((c) => {
        setConnectors(c)
        setConnectorsLoaded(true)
      })
      .catch((e) => setErrorFor('connectors', loadFailed('connectors', e)))
    api
      .catalogOptions()
      .then(setOptions)
      .catch((e) => setErrorFor('options', loadFailed('pipeline options', e)))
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
    const destDraft = connections.find((c) => c.id === draft.destConnId)
    if (destDraft) {
      void loadDestination(
        destDraft,
        connectors.find((c) => c.role === 'destination' && c.name === destDraft.connector),
      )
    }
    const id = draft.sourceConnId
    const conn = connections.find((c) => c.id === id)
    if (!id || !conn) return
    const connector = connectors.find((c) => c.role === 'source' && c.name === conn.connector)
    const info = connector?.namespace
    const open = Boolean(info) && !fixedNamespace(conn)
    const ns = open ? draft.namespace || undefined : undefined
    if (open) void loadNamespaces(id)
    if (open && !ns) return
    void loadStreams(id, ns)
    // Read with the settings the user had changed, over those the server had found: with the
    // fields' defaults in their place, a semicolon-separated file came back read by commas.
    const edits = draft.readOptions ?? {}
    const settings =
      connector?.read_schema && Object.keys(edits).length > 0
        ? shownReadOptions(connector.read_schema, { ...draft.readOptionsRead, ...edits })
        : undefined
    if (draft.stream) void loadColumns(id, draft.stream, ns, settings)
    // Once, from the draft as it was loaded.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connectionsLoaded, connectorsLoaded])

  const togglePk = (col: string) =>
    setPkEdit((pk) => (pk.includes(col) ? pk.filter((c) => c !== col) : [...pk, col]))
  const toggleCopy = (col: string) => setLeftOutEdit((leftOut) => toggled(leftOut, col))

  // The first unmet requirement, in the order the step shows its fields, so a disabled button
  // says why (it went dim with no explanation).
  const blocker = (): string | null => {
    if (step === 0) {
      if (!sourceConnId) return 'Pick a source connection.'
      if (needsNamespace && !namespace)
        return `Pick a ${(namespaceInfo?.label ?? 'namespace').toLowerCase()}.`
      if (!stream) return sourceConnector?.browsable_streams ? 'Pick a folder.' : 'Pick a table.'
      if (readProblem) return readProblem
      if (!destConnId) return 'Pick a destination connection.'
      const target = targetProblem()
      if (target) return target
      return null
    }
    // Every step past the route works on the table's columns. A reload restores the key and the
    // columns left out from the draft before they are read again: Create in that moment, or
    // after the read failed, sent no column list, and the pipeline copied every column.
    if (schemaState === 'loading') return "Reading the table's columns…"
    if (schemaState !== 'loaded')
      return step === 1
        ? "The table's columns could not be read."
        : "The table's columns could not be read: go back to Columns & key."
    if (step === 1) {
      if (columnNames.length === 0) return 'There are no columns to copy.'
      if (primaryKey.length === 0) return 'Pick at least one primary-key column.'
      if (!primaryKey.every((c) => Object.hasOwn(columns, c)))
        return 'Pick primary-key columns from this table.'
      if (keyKind !== null && !keyAccepted) return 'Accept the unverified key to go on.'
      return null
    }
    if (!primaryKey.every((c) => Object.hasOwn(columns, c)))
      return "The primary key names a column this table doesn't have: go back to Columns & key."
    // The last two steps are drawn from the options, and were an empty page without them.
    if (!options) return optionsMissing(errors.options)
    if (step === 2) {
      const read = readReason(readStrategy)
      if (read) return `Pick another read strategy: ${read}.`
      if (
        readStrategy === 'INCREMENTAL' &&
        !(Object.hasOwn(columns, cursor) && cursorChoices.includes(cursor))
      )
        return 'Pick a cursor column for Incremental.'
      if (readStrategy === 'INCREMENTAL' && !noRowCap && rowCapInvalid) return ROW_CAP_REFUSED
      const write = writeReason(writeMode)
      if (write) return `Pick another write mode: ${write}.`
      const del = deleteReason(deleteStrategy)
      if (del) return `Pick another delete handling: ${del}.`
      return null
    }
    return (
      (scheduleType === 'TIME_OF_DAY' ? timedProblem(timed) : null) ??
      invalidField ??
      retryProblem(maxRetries, retryDelaySeconds) ??
      (name.trim() ? null : 'Give the pipeline a name.') ??
      // Until pre-flight answers, what the destination would lose is unknown: a pipeline created
      // then was made with nothing shown. A check that couldn't run answers too, and doesn't hold.
      (preflightKey !== null && answered === null ? 'Waiting for the pre-flight check.' : null) ??
      (dataLoss.length > 0 && !lossAccepted ? 'Accept the data loss to create the pipeline.' : null)
    )
  }
  const why = blocker()

  // A second click while the first request is out made a second pipeline where nothing refused
  // it, or set its refusal on a wizard already gone.
  const [creating, setCreating] = useState(false)
  const createStarted = useRef(false)
  // Whether the wizard is still on the page, as ManyWizard's: a create answered after it was left
  // (another page, another organization) clears no draft and navigates nowhere.
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])
  const doCreate = async () => {
    if (createStarted.current) return
    createStarted.current = true
    setCreating(true)
    setErrorFor('create', null)
    try {
      await api.createPipeline(
        createBody(spec(), {
          name,
          typeChange,
          scheduleType,
          scheduleConfig: buildScheduleConfig(scheduleType, {
            intervalSeconds,
            slaSeconds,
            minIntervalSeconds,
            timed,
          }),
          runTimeoutSeconds,
          maxRetries,
          retryDelaySeconds,
          dataLoss,
        }),
      )
      if (!alive.current) return
      clearDraft(owner)
      onDone()
    } catch (e) {
      setErrorFor('create', errorMessage(e, 'Failed to create pipeline'))
      createStarted.current = false
      setCreating(false)
    }
  }

  // A real form, as every other: Enter in a field moves on or creates, as Next and Create pipeline
  // would, and does nothing while the step's blocker holds or a create is out (a disabled default
  // button already stops it; this is the same check, not a second rule).
  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (why) return
    if (step < STEPS.length - 1) next()
    else if (!creating) void doCreate()
  }

  return (
    <form className="card form wizard" noValidate onSubmit={submit}>
      {/* Every step by name, so the ones ahead are known before they are reached. Not links:
          Next is the only way on, since it is what checks a step. */}
      <ol className="steps" aria-label="Steps">
        {STEPS.map((name, i) => (
          <li
            key={name}
            className={i < step ? 'done' : undefined}
            aria-current={i === step ? 'step' : undefined}
          >
            <span className="step-mark">{i < step ? <CheckIcon /> : i + 1}</span>
            <span className="step-name">{name}</span>
            {i < step && <span className="visually-hidden"> (done)</span>}
          </li>
        ))}
      </ol>
      <div className="steps-head">
        <h2 ref={heading} tabIndex={-1}>
          {STEPS[step]}
        </h2>
        {stream && (
          <span className="crumb">
            {routeEndText(fromEnd)} → {routeEndText(toEnd)}
          </span>
        )}
      </div>
      {error && <ErrorText>{error}</ErrorText>}
      {connectionsLoaded && (sourceConns.length === 0 || destConns.length === 0) && (
        <p className="muted">
          A pipeline needs a source and a destination connection.{' '}
          {can('connections:create') ? (
            <>
              <Link to="/connections/new?from=wizard">Add a connection</Link> first.
            </>
          ) : (
            'Ask an administrator to add one.'
          )}
        </p>
      )}

      {step === 0 && (
        <RouteStep
          sourceConns={sourceConns}
          destConns={destConns}
          connectors={connectors}
          catalogReady={connectorsLoaded}
          // Both lists the pickers are made from, each until it answers or fails.
          connectionsLoading={
            !(connectionsLoaded || errors.connections) || !(connectorsLoaded || errors.connectors)
          }
          sourceConnId={sourceConnId}
          destConnId={destConnId}
          namespaceLabel={namespaceInfo?.label}
          namespace={configuredNamespace || namespace}
          namespaceLocked={Boolean(configuredNamespace)}
          namespaces={namespaces}
          namespacesLoading={namespaces === null && !errors.namespaces}
          stream={stream}
          streams={streams}
          streamsError={errors.streams ?? null}
          taken={taken}
          loadFolders={sourceConnector?.browsable_streams ? loadFolders : undefined}
          onSelectSource={(id) => void selectSource(id)}
          onSelectNamespace={(n) => void selectNamespace(n)}
          onSelectStream={(s) => void selectStream(s)}
          readSchema={readSchema}
          readOptions={readOptions}
          onReadOption={(key, value) => void changeReadOption(key, value)}
          onSelectDest={selectDest}
          target={
            hasTarget
              ? {
                  schema: targetSchema,
                  namespaceLabel: destNsInfo?.label ?? '',
                  namespace: targetNamespace,
                  namespaceLocked: Boolean(destFixedNs),
                  namespaces: destNamespaces,
                  namespacesLoading: destNamespaces === null && !errors.destination,
                  creatable: Boolean(destNsInfo?.creatable),
                  nameLimit: limit,
                  table: targetTable,
                  takenBy,
                  missing: nsMissing,
                  creating: creatingNs,
                  createError: createNsError,
                  onNamespace: setDestNsEdit,
                  onTable: setDestTableEdit,
                  destinationName: destConn?.name ?? '',
                  onCreateNamespace: createDestNamespace,
                  options: targetOptions,
                  onOption: (key, value) => setTargetOptionsEdit((edits) => ({ ...edits, [key]: value })),
                }
              : null
          }
        />
      )}
      {step === 1 && columnsSampled && Object.keys(columns).length > 0 && (
        <p className="muted small">
          These columns come from a sample of the folder's files, the first by name rather than the newest.
          The first run reads the newest and adds any column they have.
        </p>
      )}
      {step === 1 && (
        <KeyStep
          state={schemaState}
          onRetry={() =>
            void loadColumns(sourceConnId, stream, chosenNamespace || undefined, readOptions ?? undefined)
          }
          columns={columns}
          primaryKey={primaryKey}
          primaryKeyLocked={!ownKey}
          onTogglePk={togglePk}
          keyChoice={
            uniqueKeys && uniqueKeys.length > 0 && (uniqueKeys.length > 1 || mayOverride)
              ? {
                  declared: uniqueKeys,
                  chosen: ownKey ? 'own' : chosenKey,
                  ownOffered: mayOverride,
                  onChoose: (c) => setKeyChoice(c === 'own' ? 'own' : uniqueKeys[c].columns),
                }
              : undefined
          }
          keyWarning={
            keyKind
              ? {
                  kind: keyKind,
                  view: declared.view,
                  accepted: keyAccepted,
                  onAccept: (yes) => setKeyAcceptedFor(yes ? keyMark : null),
                }
              : undefined
          }
          copied={wholeJson ? undefined : copied}
          copyLocked={alwaysCopied}
          onToggleCopy={toggleCopy}
          everyColumn={columnsSent === undefined}
        />
      )}
      {step === 2 && options && (
        <BehaviorStep
          options={options}
          readStrategy={readStrategy}
          writeMode={writeMode}
          deleteStrategy={deleteStrategy}
          typeChange={typeChange}
          cursorColumn={cursor}
          cursorColumns={cursorChoices}
          readReason={readReason}
          writeReason={writeReason}
          deleteReason={deleteReason}
          onRead={setReadStrategy}
          onWrite={setWriteMode}
          onDelete={setDeleteStrategy}
          onTypeChange={setTypeChange}
          onCursor={setCursorColumn}
          maxRowsPerRun={maxRowsPerRun}
          onMaxRowsPerRun={setMaxRowsPerRun}
          onRowCapInvalid={setRowCapInvalid}
          noRowCap={noRowCap}
          cdcPrerequisites={sourceConnector?.cdc_prerequisites}
          lineage={lineage}
          onLineage={setLineage}
        />
      )}
      {step === 3 && options && (
        <ScheduleStep
          options={options}
          scheduleType={scheduleType}
          intervalSeconds={intervalSeconds}
          slaSeconds={slaSeconds}
          minIntervalSeconds={minIntervalSeconds}
          timed={timed}
          runTimeoutSeconds={runTimeoutSeconds}
          maxRetries={maxRetries}
          retryDelaySeconds={retryDelaySeconds}
          maxRowsPerRun={rowCap}
          name={name}
          from={fromEnd}
          to={toEnd}
          readStrategy={readStrategy}
          writeMode={writeMode}
          deleteStrategy={deleteStrategy}
          typeChange={typeChange}
          lineage={lineage}
          primaryKey={primaryKey}
          unverifiedKey={keyAccepted ? keyKind : null}
          copiedColumns={columnsSent ?? null}
          readSettings={readSchema && readOptions ? describeReadOptions(readSchema, readOptions, true) : ''}
          targetSettings={hasTarget ? describeTargetOptions(targetSchema, targetOptions) : []}
          validation={validation}
          validationWarning={validationWarning}
          lossAccepted={lossAccepted}
          onLossAccepted={(accepted) => setLossAcceptedFor(accepted ? lossKey : null)}
          onScheduleType={setScheduleType}
          onInterval={setIntervalSeconds}
          onSla={setSlaSeconds}
          onMinInterval={setMinIntervalSeconds}
          onTimed={setTimed}
          onRunTimeout={setRunTimeoutSeconds}
          onMaxRetries={setMaxRetries}
          onInvalid={reportInvalid}
          onRetryDelay={setRetryDelaySeconds}
          onName={(v) => {
            setNameTouched(true)
            setNameEdit(v)
          }}
        />
      )}

      <div className="actions">
        {step < STEPS.length - 1 ? (
          <button type="submit" disabled={Boolean(why)} aria-describedby={why ? 'wizard-why' : undefined}>
            Next
          </button>
        ) : (
          <button
            type="submit"
            disabled={Boolean(why) || creating}
            aria-describedby={why ? 'wizard-why' : undefined}
          >
            <BusyLabel busy={creating} doing="Creating…">
              Create pipeline
            </BusyLabel>
          </button>
        )}
        {step > 0 && (
          <button type="button" className="link" onClick={() => goTo(step - 1)}>
            Back
          </button>
        )}
        <button
          type="button"
          className="link"
          onClick={() => {
            clearDraft(owner)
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
    </form>
  )
}
