import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import {
  api,
  ApiError,
  type CatalogOptions,
  type Connection,
  type ConnectorCatalogEntry,
  type ValidateResult,
} from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useCan } from '../auth/permissions'
import { CheckIcon } from '../components/ActionIcons'
import BusyLabel from '../components/BusyLabel'
import { DataLossByTable } from '../components/DataLoss'
import ErrorText from '../components/ErrorText'
import ScheduleFields, { RetryFields, RunTimeoutField } from '../components/ScheduleFields'
import Select from '../components/Select'
import { nameLimit } from '../lib/bytes'
import { connectorName } from '../lib/connectors'
import { errorMessage, loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { useLatestRequest } from '../lib/latest'
import { workQueue } from '../lib/pool'
import {
  DEFAULT_MAX_RETRIES,
  DEFAULT_RETRY_DELAY_SECONDS,
  MAX_ROWS_PER_RUN,
  buildScheduleConfig,
  defaultTimed,
  timedProblem,
  retryProblem,
} from '../lib/schedule'
import type { TimedSchedule } from '../lib/schedule'
import { placeText } from '../lib/target'
import { shownTargetOptions, type TargetOptions } from '../lib/targetOptions'
import BehaviorStep from './BehaviorStep'
import { deleteReasonOf, noRowCapOf, readReasonOf, useBehaviorCorrection, writeReasonOf } from './behavior'
import {
  cursorChoices,
  cursorLabel,
  fitTables,
  MAX_TABLES,
  POOL,
  sameAsSent,
  type Schemas,
  type Setup,
} from './many'
import ManyReview, { type ReviewRow } from './ManyReview'
import { draftOwner } from './draft'
import { clearManyDraft, loadManyDraft, saveManyDraft } from './manyDraft'
import { connectionChoice, createBody, type TargetContext, type WrittenTarget } from './route'
import TablePicker from './TablePicker'
import TargetFields from './TargetFields'

// No source picked yet: one array, so the effect that reads it doesn't run on every render.
const NO_STRATEGIES: string[] = []
// Several tables are judged one by one in the review, so nothing is ruled out for all of them.
const ANY_TABLE = { noCdc: false, noIncremental: false, unverifiedKey: false }

const STEPS = ['Route', 'Behavior', 'Schedule', 'Review & create']

// The namespace a connection fixes, as the server says it (`namespace`), never its `config`.
function fixedNamespace(conn: Connection | undefined): string {
  return conn?.namespace ?? ''
}

// The wizard of several tables (#426): one source and one destination, the tables ticked, and
// one behavior and schedule for all of them, making a pipeline per table. Where a pipeline
// writes, what a request carries and which options are offered are the wizard of one's rules
// (route.ts, behavior.ts); what each table gets, or why it is left out, is many.ts's.
export default function ManyWizard({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const can = useCan()
  // Listing pipelines, and what they write, is for someone who may view them; without it the
  // API is the one to refuse a name or a table already taken.
  const canList = can('pipelines:view')
  // The route only renders for someone signed in.
  // A draft is for one person in one organization: its connections are that organization's.
  const owner = draftOwner(useAuth().user)
  const [draft] = useState(() => loadManyDraft(owner))
  const [params, setParams] = useSearchParams()
  const heading = useRef<HTMLHeadingElement>(null)
  const [connections, setConnections] = useState<Connection[]>([])
  const [connectors, setConnectors] = useState<ConnectorCatalogEntry[]>([])
  const [options, setOptions] = useState<CatalogOptions | null>(null)
  const [connectionsLoaded, setConnectionsLoaded] = useState(false)
  const [connectorsLoaded, setConnectorsLoaded] = useState(false)

  const [sourceConnId, setSourceConnId] = useState(draft.sourceConnId ?? '')
  const [namespace, setNamespace] = useState(draft.namespace ?? '')
  const [namespaces, setNamespaces] = useState<string[] | null>(null)
  const [tables, setTables] = useState<string[]>(draft.tables ?? [])
  const [turn, setTurn] = useState(0)
  const [streams, setStreams] = useState<string[] | null>(null)
  const [taken, setTaken] = useState<Record<string, { id: string; name: string }>>({})
  // Each ticked table's columns as the source answered, kept while the source and its
  // namespace stay the same.
  const [schemas, setSchemas] = useState<Schemas>({})

  const [destConnId, setDestConnId] = useState(draft.destConnId ?? '')
  // What the user chose for where to write; empty means the default derived from the route.
  const [destNsEdit, setDestNsEdit] = useState(draft.destNamespace ?? '')
  const [targetOptionsEdit, setTargetOptionsEdit] = useState<TargetOptions>(draft.targetOptions ?? {})
  const [destNamespaces, setDestNamespaces] = useState<string[] | null>(null)
  const [targets, setTargets] = useState<WrittenTarget[]>([])
  const [creatingNs, setCreatingNs] = useState(false)
  const [createNsError, setCreateNsError] = useState<string | null>(null)

  const [readStrategy, setReadStrategy] = useState(draft.readStrategy ?? 'FULL_LOAD')
  const [cursorColumn, setCursorColumn] = useState(draft.cursorColumn ?? '')
  const [writeMode, setWriteMode] = useState(draft.writeMode ?? 'MERGE')
  const [deleteStrategy, setDeleteStrategy] = useState(draft.deleteStrategy ?? 'IGNORE')
  const [typeChange, setTypeChange] = useState(draft.typeChange ?? 'STOP')
  const [lineage, setLineage] = useState<string[]>(draft.lineage ?? [])
  const [maxRowsPerRun, setMaxRowsPerRun] = useState<number | null>(draft.maxRowsPerRun ?? null)
  const [rowCapInvalid, setRowCapInvalid] = useState(false)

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
  const [maxRetries, setMaxRetries] = useState(draft.maxRetries ?? DEFAULT_MAX_RETRIES)
  const [retryDelaySeconds, setRetryDelaySeconds] = useState(
    draft.retryDelaySeconds ?? DEFAULT_RETRY_DELAY_SECONDS,
  )

  useEffect(() => {
    saveManyDraft(
      {
        sourceConnId,
        namespace,
        tables,
        destConnId,
        destNamespace: destNsEdit,
        targetOptions: targetOptionsEdit,
        readStrategy,
        cursorColumn,
        writeMode,
        deleteStrategy,
        typeChange,
        lineage,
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
      },
      owner,
    )
  }, [
    sourceConnId,
    namespace,
    tables,
    destConnId,
    destNsEdit,
    targetOptionsEdit,
    readStrategy,
    cursorColumn,
    writeMode,
    deleteStrategy,
    typeChange,
    lineage,
    scheduleType,
    intervalSeconds,
    slaSeconds,
    minIntervalSeconds,
    timed,
    runTimeoutSeconds,
    maxRowsPerRun,
    maxRetries,
    retryDelaySeconds,
    owner,
  ])

  // Whether the wizard is still on the page: a pass of creates, or a queue of checks, stops when
  // it is left (another page, a sign-in after the session ended).
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  const [error, setErrorFor, errors] = useErrorSlots()
  const beginNamespacesRequest = useLatestRequest()
  const beginStreamsRequest = useLatestRequest()
  const beginDestRequest = useLatestRequest()
  const beginCreateNsRequest = useLatestRequest()

  const sourceConn = connections.find((c) => c.id === sourceConnId)
  const sourceConnector = connectors.find((c) => c.role === 'source' && c.name === sourceConn?.connector)
  const namespaceInfo = sourceConnector?.namespace
  const configuredNamespace = namespaceInfo ? fixedNamespace(sourceConn) : ''
  const needsNamespace = Boolean(namespaceInfo) && !configuredNamespace
  // What each pipeline carries: only a choice the connection did not already make for it.
  const chosenNamespace = needsNamespace ? namespace : ''
  const sourceNamespace = configuredNamespace || namespace || namespaceInfo?.default || ''
  const supportedRead = sourceConnector?.supported_strategies ?? NO_STRATEGIES

  const destConn = connections.find((c) => c.id === destConnId)
  const destConnector = connectors.find((c) => c.role === 'destination' && c.name === destConn?.connector)
  // The most first runs that go at once: the smaller of the two connections' limits, null when
  // neither has one and only the workers bound it.
  const limits = [sourceConn?.max_concurrent_runs, destConn?.max_concurrent_runs].filter(
    (n): n is number => n != null,
  )
  const atATime = limits.length > 0 ? Math.min(...limits) : null
  const targetSchema = destConnector?.target_schema
  const destNsInfo = destConnector?.namespace
  const destFixedNs = destNsInfo ? fixedNamespace(destConn) : ''
  const hasTarget = Boolean(targetSchema)
  const targetNamespace = destNsInfo
    ? destFixedNs ||
      destNsEdit ||
      (targetSchema?.properties?.namespace?.['x-default-from'] === 'source.namespace'
        ? sourceNamespace
        : '') ||
      destNsInfo.default ||
      ''
    : ''
  const targetOptions = shownTargetOptions(targetSchema, targetOptionsEdit)
  const destNoun = (destNsInfo?.label ?? '').toLowerCase()
  const limit = nameLimit(destConnector)
  const nsMissing = Boolean(
    destNsInfo?.creatable && destNamespaces && targetNamespace && !destNamespaces.includes(targetNamespace),
  )
  // What deciding each table's target needs (route.ts); the review reads it.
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
  const namespaceProblem = (): string | null => {
    if (!hasTarget || !destConnId) return null
    if (destNsInfo && !targetNamespace) return `Pick a ${destNoun}.`
    if (limit && limit.size(targetNamespace) > limit.max)
      return `The ${destNoun} name is ${limit.size(targetNamespace)} ${limit.unit}; the destination allows ${limit.max}.`
    if (nsMissing) return `Create ${destNoun} '${targetNamespace}' or pick another.`
    return null
  }

  // The ticked tables' columns, read when Route is left and kept for this source and namespace.
  // A table is asked for once; an answer for a source left behind is dropped.
  // `turn` counts the changes of source and namespace: a read asked before one is not this
  // route's, though the route is changed back to the very same source and namespace.
  const scope = `${turn}\u0000${sourceConnId}\u0000${chosenNamespace}`
  const scopeNow = useRef(scope)
  const asked = useRef(new Set<string>())
  useEffect(() => {
    scopeNow.current = scope
  }, [scope])
  // One queue for every read, POOL out at once however often Route is left; a read for a source
  // or namespace left behind is dropped when its turn comes.
  type SchemaRead = { table: string; scope: string; connId: string; namespace: string }
  const schemaQueue = useRef(
    workQueue<SchemaRead>(POOL, {
      wanted: (read) => alive.current && read.scope === scopeNow.current,
      dropped: (read) => asked.current.delete(`${read.scope}\u0000${read.table}`),
      work: async (read) => {
        let answer: Schemas[string]
        try {
          answer = {
            ok: true,
            schema: await api.streamSchema(read.connId, read.table, read.namespace || undefined),
          }
        } catch (e) {
          answer = { ok: false, error: errorMessage(e) }
        }
        if (alive.current && scopeNow.current === read.scope)
          setSchemas((prev) => ({ ...prev, [read.table]: answer }))
      },
    }),
  )
  const readSchemas = (wanted: string[]) => {
    const todo = wanted.filter((t) => !asked.current.has(`${scope}\u0000${t}`))
    for (const t of todo) asked.current.add(`${scope}\u0000${t}`)
    schemaQueue.current.add(
      todo.map((table) => ({ table, scope, connId: sourceConnId, namespace: chosenNamespace })),
    )
  }
  const answered = tables.filter((t) => Object.hasOwn(schemas, t)).length
  const reading = answered < tables.length

  const readReason = (rs: string) => readReasonOf(supportedRead, ANY_TABLE, rs)
  const writeReason = (m: string) => writeReasonOf(destConnector, options, readStrategy, m)
  const deleteReason = (d: string) =>
    deleteReasonOf(destConnector, options, readStrategy, writeMode, d, sourceConnector)
  useBehaviorCorrection({
    options,
    supportedRead,
    limits: ANY_TABLE,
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
  const cursors = cursorChoices(tables, schemas)
  // The ticked tables whose columns couldn't be read: none of them offers a cursor, and the review,
  // where each can be read again from its row, is past the cursor's choice.
  const unread = tables.filter((t) => Object.hasOwn(schemas, t) && !schemas[t].ok)
  const unreadWhy = unread.length > 0 ? schemas[unread[0]] : undefined
  const noRowCap = noRowCapOf(sourceConnector)
  const rowCap = readStrategy === 'INCREMENTAL' && !noRowCap ? maxRowsPerRun : null

  // The first unmet requirement of each step, in the order the step shows its fields.
  const routeBlocker = (): string | null => {
    if (!sourceConnId) return 'Pick a source connection.'
    if (needsNamespace && !namespace) return `Pick a ${(namespaceInfo?.label ?? 'namespace').toLowerCase()}.`
    if (tables.length === 0) return 'Pick at least one table.'
    if (tables.length > MAX_TABLES) return `Up to ${MAX_TABLES.toLocaleString('en-US')} tables at a time.`
    if (!destConnId) return 'Pick a destination connection.'
    return namespaceProblem()
  }
  const behaviorBlocker = (): string | null => {
    const read = readReason(readStrategy)
    if (read) return `Pick another read strategy: ${read}.`
    if (readStrategy === 'INCREMENTAL') {
      if (reading) return "Reading the tables' columns…"
      if (!cursors.some((c) => c.column === cursorColumn)) return 'Pick a cursor column for Incremental.'
      if (!noRowCap && rowCapInvalid)
        return `Rows per run takes a whole number from 1 to ${MAX_ROWS_PER_RUN.toLocaleString('en-US')}, or nothing.`
    }
    const write = writeReason(writeMode)
    if (write) return `Pick another write mode: ${write}.`
    const del = deleteReason(deleteStrategy)
    if (del) return `Pick another delete handling: ${del}.`
    return null
  }
  const scheduleBlocker = (): string | null =>
    (scheduleType === 'TIME_OF_DAY' ? timedProblem(timed) : null) ??
    retryProblem(maxRetries, retryDelaySeconds)

  // The step lives in the URL beside tables=many, capped at the first step that can't be passed.
  // What only waits (the tables' columns) never sends a reload back a step.
  // Once Create is pressed the list created from is kept (below), and the wizard stays on the
  // review wherever the address goes: the earlier steps would change what a retry sends.
  const [pass, setPass] = useState<ReviewRow[] | null>(null)
  const rawStep = params.get('step')
  const requestedStep = Number(rawStep)
  const requested = Math.min(
    Math.max((Number.isInteger(requestedStep) ? requestedStep : 1) - 1, 0),
    STEPS.length - 1,
  )
  const reachable = routeBlocker()
    ? 0
    : readStrategy === 'INCREMENTAL' && !cursorColumn
      ? 1
      : scheduleBlocker()
        ? 2
        : 3
  const step = pass ? STEPS.length - 1 : Math.min(requested, reachable)
  const goTo = (n: number, replace = false) => setParams({ tables: 'many', step: String(n + 1) }, { replace })
  useEffect(() => {
    if (rawStep !== null && rawStep !== String(step + 1)) {
      setParams({ tables: 'many', step: String(step + 1) }, { replace: true })
    }
  }, [rawStep, step, setParams])

  const shownStep = useRef(step)
  useEffect(() => {
    if (shownStep.current === step) return
    shownStep.current = step
    heading.current?.focus()
  }, [step])

  // Past Route every step works on the tables' columns: read whatever hasn't been, which is all
  // of them after a reload, since a draft keeps choices and never what was read.
  const ready = connectionsLoaded && connectorsLoaded
  useEffect(() => {
    if (step > 0 && ready) readSchemas(tables)
    // readSchemas reads the route as it is now; the tables and the scope say when to read again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step > 0, ready, tables, scope])

  // A table whose columns couldn't be read is asked for again from its row.
  const retrySchemas = (again: string[]) => {
    for (const table of again) asked.current.delete(`${scope}\u0000${table}`)
    setSchemas((prev) => Object.fromEntries(Object.entries(prev).filter(([t]) => !again.includes(t))))
    readSchemas(again)
  }
  const retrySchema = (table: string) => retrySchemas([table])

  // The review. The organization's pipeline names, so a default name already taken is found
  // before create: asked each time the review opens, and only of someone who may list them.
  // Nothing is judged until the source has listed its tables for this visit: a restored table
  // it no longer lists, or that has a pipeline now, is unticked by that answer first.
  const onReview = step === 3 && ready && streams !== null
  const beginNamesRequest = useLatestRequest()
  // undefined: not answered yet; null: they couldn't be listed.
  const [existingNames, setExistingNames] = useState<string[] | null | undefined>(undefined)
  useEffect(() => {
    if (!onReview || !canList) return
    const isCurrent = beginNamesRequest()
    setErrorFor('pipelines', null)
    api
      .listPipelines()
      .then((pipelines) => {
        if (isCurrent()) setExistingNames(pipelines.map((p) => p.name))
      })
      .catch((e) => {
        if (!isCurrent()) return
        setExistingNames(null)
        setErrorFor('pipelines', loadFailed('pipelines', e))
      })
  }, [onReview, canList, beginNamesRequest, setErrorFor])
  const namesKnown = !canList || existingNames !== undefined

  // In the order the source lists them, which is the order names are given out in.
  const ordered = streams ? [...tables].sort((a, b) => streams.indexOf(a) - streams.indexOf(b)) : tables
  // Pre-flight's answers, by what was asked: a refusal leaves its table out, and frees the names
  // it would have taken for the tables after it.
  const [checks, setChecks] = useState<Record<string, ValidateResult | null>>({})
  const setup: Setup = {
    sourceConnId,
    destConnId,
    sourcePlaceOf: (table) => placeText(configuredNamespace || namespace, table, namespaceInfo?.separator),
    destName: destConn?.name ?? '',
    sourceNamespaceSent: chosenNamespace,
    destNamespaceFixed: Boolean(destFixedNs),
    target: targetContext,
    readStrategy,
    cursor: cursorColumn,
    writeMode,
    deleteStrategy,
    lineage,
    rowCap,
    existingNames: canList ? (existingNames ?? null) : null,
    listed: streams ?? [],
    refused: (spec) => {
      const key = JSON.stringify(spec)
      const check = Object.hasOwn(checks, key) ? checks[key] : null
      return check && !check.valid ? check.errors.join('; ') : null
    },
  }
  const fits = onReview ? fitTables(ordered, schemas, setup) : []

  // Pre-flight, per table that fits, kept by what it was asked about: an answer shows only for
  // a table whose request is still that one, so a change of setup asks again and an answer
  // that lands late for the old one changes nothing.
  // One queue for every pre-flight of this wizard, POOL out at once however the review was
  // reached: a spec is queued once a visit, and dropped unasked if it is no longer what would be
  // sent. An answer counts only for the visit to the review that asked it: one from an earlier
  // visit, for the very same request, must not make a row Ready before this visit's answers.
  const checked = useRef(new Set<string>())
  const wantedNow = useRef(new Set<string>())
  const visit = useRef(0)
  // Each arrival at the review is a visit, however it was reached (Next, the browser's Back and
  // Forward, a typed address), and asks pre-flight afresh, as the wizard of one does: a refusal
  // for something since put right is not kept. The step is watched as it renders, so the answers
  // of the visit before are gone before this one's first paint.
  const [visitNo, setVisitNo] = useState(0)
  const [stepSeen, setStepSeen] = useState(step)
  if (stepSeen !== step) {
    setStepSeen(step)
    if (step === STEPS.length - 1) {
      setVisitNo((n) => n + 1)
      setChecks({})
    }
  }
  useEffect(() => {
    visit.current = visitNo
    checked.current.clear()
    checkQueue.current.clear()
  }, [visitNo])
  type Check = { spec: Record<string, unknown>; key: string; visit: number }
  const checkQueue = useRef(
    workQueue<Check>(POOL, {
      wanted: (c) => alive.current && c.visit === visit.current && wantedNow.current.has(c.key),
      dropped: (c) => {
        if (c.visit === visit.current) checked.current.delete(c.key)
      },
      work: async (c) => {
        // It couldn't run: the server validates on create, as the wizard of one says.
        const result = await api.validatePipeline(c.spec).catch(() => null)
        if (alive.current && c.visit === visit.current) setChecks((prev) => ({ ...prev, [c.key]: result }))
      },
    }),
  )
  const specs = namesKnown ? fits.flatMap((f) => (f.state === 'fits' ? [f.spec] : [])) : []
  const specKeys = specs.map((spec) => JSON.stringify(spec))
  useEffect(() => {
    wantedNow.current = new Set(specKeys)
    const todo = specs.flatMap((spec, i) =>
      checked.current.has(specKeys[i]) ? [] : [{ spec, key: specKeys[i] }],
    )
    for (const c of todo) checked.current.add(c.key)
    checkQueue.current.add(todo.map((c) => ({ ...c, visit: visit.current })))
    // The keys are the specs as text: the specs are new objects on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [specKeys.join('\n'), visitNo])

  const liveRows: ReviewRow[] = fits.map((fit) => {
    if (fit.state === 'waiting') return { table: fit.table, state: 'checking' }
    if (fit.state === 'out')
      return { table: fit.table, state: 'out', reason: fit.reason, retry: fit.retry === 'schema' }
    const row = { table: fit.table, name: fit.name, writesTo: fit.writesTo, spec: fit.spec }
    const key = JSON.stringify(fit.spec)
    if (!namesKnown || !Object.hasOwn(checks, key)) return { ...row, state: 'checking' }
    const check = checks[key]
    return { ...row, state: 'ready', losses: check?.data_loss ?? [], unchecked: check === null }
  })

  // Once Create is pressed the list is the one that was created from: nothing read or checked
  // afterwards moves a row. Each row's outcome is laid over it as it lands.
  const [made, setMade] = useState<
    Record<string, Pick<ReviewRow, 'state' | 'reason' | 'pipelineId' | 'unsure' | 'sent'>>
  >({})
  const rows = (pass ?? liveRows).map((row) =>
    Object.hasOwn(made, row.table) ? { ...row, ...made[row.table] } : row,
  )
  const count = (state: ReviewRow['state']) => rows.filter((r) => r.state === state).length
  const readyRows = liveRows.filter((r) => r.state === 'ready')
  const checking = liveRows.filter((r) => r.state === 'checking').length
  const unchecked = readyRows.some((r) => r.unchecked)

  // What the destination would hold less of (#264), per table, accepted once for the list shown:
  // a list that changes asks again.
  const lossTables = readyRows.flatMap((r) =>
    r.losses && r.losses.length > 0 ? [{ table: r.table, losses: r.losses }] : [],
  )
  // For these requests and this very list, as in the wizard of one: a changed setup asks again
  // even when its pre-flights name the same columns.
  const lossKey = JSON.stringify(readyRows.map((r) => [r.spec, r.losses ?? []]))
  const [lossAcceptedFor, setLossAcceptedFor] = useState<string | null>(null)
  const lossAccepted = lossAcceptedFor === lossKey

  const reviewBlocker = (): string | null => {
    if (pass) return null
    if (streams === null)
      return errors.streams
        ? "The source's tables could not be listed: go back to Route."
        : "Reading the source's tables…"
    if (checking > 0)
      return `Checking ${checking.toLocaleString('en-US')} ${checking === 1 ? 'table' : 'tables'}…`
    if (readyRows.length === 0) return 'No table can take this setup.'
    if (lossTables.length > 0 && !lossAccepted) return 'Accept the data loss to create the pipelines.'
    return null
  }

  // One create after another, in list order; a failure is that row's, and the pass goes on. A
  // second press while a pass is out does nothing.
  const [creating, setCreating] = useState(false)
  const passOut = useRef(false)
  const createRows = async (wanted: ReviewRow[], again = false) => {
    if (passOut.current) return
    passOut.current = true
    setCreating(true)
    // A create that failed with no refusal from the API (its answer lost, a server error) may have
    // been made all the same. Before such a row is tried again, a pipeline that is the very one it
    // sent, setting for setting (many.ts:sameAsSent), is taken for it: sent again it would only be
    // refused for its name, and stay Failed with no link. One the API refused is simply sent again.
    // The draft is the user's until a pipeline exists (a pass that made nothing can be put right
    // and run again, below), and is let go with the first one made, while the wizard is still on
    // the page: an answer that lands after it was left must not clear a draft begun since.
    const used = () => {
      if (alive.current) clearManyDraft(owner)
    }
    const unsure = again && canList && wanted.some((row) => row.unsure)
    const existing = unsure ? await api.listPipelines().catch(() => []) : []
    for (const row of wanted) {
      if (!alive.current) break
      const sent = row.sent
      const already = row.unsure && sent ? existing.find((p) => sameAsSent(p, sent)) : undefined
      if (already) {
        setMade((prev) => ({ ...prev, [row.table]: { state: 'created', pipelineId: already.id } }))
        used()
        continue
      }
      setMade((prev) => ({ ...prev, [row.table]: { state: 'creating' } }))
      const body = createBody(row.spec ?? {}, {
        name: row.name ?? '',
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
        dataLoss: row.losses ?? [],
      })
      try {
        const pipeline = await api.createPipeline(body)
        setMade((prev) => ({ ...prev, [row.table]: { state: 'created', pipelineId: pipeline.id } }))
        used()
      } catch (e) {
        setMade((prev) => ({
          ...prev,
          [row.table]: {
            state: 'failed',
            reason: errorMessage(e, 'Failed to create pipeline'),
            // Only a 4xx is the API saying no; anything else leaves the outcome unknown. And a
            // conflict on a row whose first answer was lost settles nothing: it is what the API
            // says when that first create was made.
            unsure:
              !(e instanceof ApiError && e.status >= 400 && e.status < 500) ||
              (Boolean(row.unsure) && e instanceof ApiError && e.status === 409),
            sent: body,
          },
        }))
      }
    }
    passOut.current = false
    setCreating(false)
  }
  // Nothing was made only when the API said so of every row: a create whose answer was lost may
  // exist, and until Retry failed has settled it (found, or refused) the setup stays as sent.
  const madeNothing = rows.every((r) => r.state !== 'created' && !(r.state === 'failed' && r.unsure))
  // A pass that made nothing (every create refused, say for a schedule the API won't take) is no
  // reason to start over: the review lets go of it, and the setup can be changed.
  const undoPass = () => {
    setPass(null)
    setMade({})
    goTo(STEPS.length - 2)
  }
  const startPass = () => {
    if (passOut.current || pass) return
    // A row left out for columns that couldn't be read offers no second read: it changes nothing now.
    setPass(liveRows.map((row) => ({ ...row, retry: false })))
    void createRows(readyRows)
  }
  const failed = rows.filter((r) => r.state === 'failed')
  const scheduled = scheduleType !== 'MANUAL'

  const blocker = (): string | null =>
    step === 0
      ? routeBlocker()
      : step === 1
        ? behaviorBlocker()
        : step === 2
          ? scheduleBlocker()
          : reviewBlocker()
  const why = blocker()

  // Choices made for one source don't carry over to another: its tables are other tables, and it
  // may not support the read strategy.
  const resetSourceChoices = () => {
    setTurn((n) => n + 1)
    setTables([])
    setSchemas({})
    asked.current.clear()
    setStreams(null)
    setTaken({})
    setCursorColumn('')
  }
  const selectSource = async (id: string) => {
    setSourceConnId(id)
    setDestNsEdit('')
    setNamespace('')
    setNamespaces(null)
    resetSourceChoices()
    const conn = connections.find((c) => c.id === id)
    const connector = connectors.find((c) => c.role === 'source' && c.name === conn?.connector)
    const supported = connector?.supported_strategies ?? []
    if (supported.length > 0 && !supported.includes(readStrategy)) setReadStrategy(supported[0])
    for (const slot of ['namespaces', 'streams']) setErrorFor(slot, null)
    if (connector?.namespace && !fixedNamespace(conn)) {
      beginStreamsRequest()
      await loadNamespaces(id)
    } else {
      beginNamespacesRequest()
      await loadStreams(id)
    }
  }
  const selectNamespace = async (n: string) => {
    setNamespace(n)
    setDestNsEdit('')
    resetSourceChoices()
    await loadStreams(sourceConnId, n)
  }
  const selectDest = (id: string) => {
    setDestConnId(id)
    setDestNsEdit('')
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
  async function loadStreams(id: string, ns?: string) {
    const isCurrent = beginStreamsRequest()
    setErrorFor('streams', null)
    if (!id) return
    try {
      const { streams, pipelines } = await api.listStreams(id, ns)
      if (isCurrent()) {
        setStreams(streams)
        setTaken(pipelines)
        // A restored table the source no longer lists, or that has a pipeline now, can't be
        // unticked in the list: it goes here.
        setTables((ticked) => {
          const kept = ticked.filter((t) => streams.includes(t) && !Object.hasOwn(pipelines, t))
          return kept.length === ticked.length ? ticked : kept
        })
      }
    } catch (e) {
      if (isCurrent()) setErrorFor('streams', errorMessage(e))
    }
  }
  async function loadDestination(conn: Connection | undefined, connector: ConnectorCatalogEntry | undefined) {
    const isCurrent = beginDestRequest()
    setErrorFor('destination', null)
    if (!conn) return
    const ns = connector?.namespace
    // The pipelines already writing here come from the control plane, never the destination:
    // asked for on their own, so a destination that can't be reached doesn't hide them.
    const loads: Promise<void>[] = []
    if (connector?.target_schema && canList)
      loads.push(
        api.listTargets(conn.id).then(({ targets }) => {
          if (isCurrent()) setTargets(targets)
        }),
      )
    if (ns && (ns.creatable || !fixedNamespace(conn)))
      loads.push(
        api.listNamespaces(conn.id, 'destination').then(({ namespaces }) => {
          if (isCurrent()) setDestNamespaces(namespaces)
        }),
      )
    for (const result of await Promise.allSettled(loads))
      if (result.status === 'rejected' && isCurrent()) setErrorFor('destination', errorMessage(result.reason))
  }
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

  // Restore what a reload cleared: the lists behind the saved choices, once the connections and
  // the catalog say what the saved source asks for.
  const restored = useRef(false)
  useEffect(() => {
    if (restored.current || !ready) return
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
    const open = Boolean(connector?.namespace) && !fixedNamespace(conn)
    const ns = open ? draft.namespace || undefined : undefined
    if (open) void loadNamespaces(id)
    if (open && !ns) return
    void loadStreams(id, ns)
    // Once, from the draft as it was loaded.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready])

  // A real form, as the wizard of one: Enter moves on as Next would, and does nothing while the
  // step's blocker holds.
  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (why) return
    if (step < STEPS.length - 1) {
      goTo(step + 1)
    } else if (!pass) startPass()
    else if (!creating) onDone()
  }

  // A source this flow can't take stays in the list, disabled with the reason, like one the
  // user may not use.
  const sourceOption = (c: Connection) => {
    const connector = connectors.find((x) => x.role === 'source' && x.name === c.connector)
    const choice = connectionChoice(c)
    const note = choice.disabled
      ? choice.note
      : connector?.browsable_streams
        ? 'Folders are set up one at a time'
        : connector?.read_schema
          ? 'Its read settings are chosen one table at a time'
          : undefined
    return {
      value: c.id,
      label: `${c.name} (${connectorName(connectors, c.connector)})`,
      // What rules it out, else what a paused one says of itself.
      ...(note ? { disabled: true, note } : choice),
    }
  }
  const destOption = (c: Connection) => ({
    value: c.id,
    label: `${c.name} (${connectorName(connectors, c.connector)})`,
    ...connectionChoice(c),
  })
  const sourceConns = connections.filter((c) => c.roles.includes('source'))
  const destConns = connections.filter((c) => c.roles.includes('destination'))
  const connectionsLoading =
    !(connectionsLoaded || errors.connections) || !(connectorsLoaded || errors.connectors)
  const listed = Boolean(sourceConnId) && (!needsNamespace || Boolean(namespace))
  const nsLabel = namespaceInfo?.label
  const shownNamespace = configuredNamespace || namespace

  return (
    <form className="card form wizard" noValidate onSubmit={submit}>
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
        {tables.length > 0 && (
          <span className="crumb">
            {sourceConn?.name ?? '…'} → {destConn?.name ?? '…'}, {tables.length.toLocaleString('en-US')}{' '}
            {tables.length === 1 ? 'table' : 'tables'}
          </span>
        )}
      </div>
      {error && <ErrorText>{error}</ErrorText>}
      {connectionsLoaded && (sourceConns.length === 0 || destConns.length === 0) && (
        <p className="muted">
          A pipeline needs a source and a destination connection.{' '}
          {can('connections:create') ? (
            <>
              <Link to="/connections/new?from=wizard&tables=many">Add a connection</Link> first.
            </>
          ) : (
            'Ask an administrator to add one.'
          )}
        </p>
      )}

      {step === 0 && (
        <>
          <label>
            <span>
              Source connection<span aria-hidden="true"> *</span>
            </span>
            <Select
              required
              value={sourceConnId}
              disabled={!connectorsLoaded}
              loading={connectionsLoading ? 'Loading connections…' : undefined}
              placeholder="Select a connection…"
              options={sourceConns.map(sourceOption)}
              onChange={(id) => void selectSource(id)}
            />
          </label>
          {nsLabel && sourceConnId && (
            <label>
              <span>
                {nsLabel}
                <span aria-hidden="true"> *</span>
              </span>
              <Select
                required
                value={shownNamespace}
                disabled={Boolean(configuredNamespace)}
                loading={
                  namespaces === null && !errors.namespaces && !configuredNamespace && !namespace
                    ? `Loading ${nsLabel.toLowerCase()}s…`
                    : undefined
                }
                placeholder={`Select a ${nsLabel.toLowerCase()}…`}
                options={[...new Set([...(namespaces ?? []), shownNamespace].filter(Boolean))].map((n) => ({
                  value: n,
                  label: n,
                }))}
                onChange={(n) => void selectNamespace(n)}
              />
            </label>
          )}
          {listed && (
            <TablePicker
              // What was filtered belongs to this source and the level above its tables.
              key={scope}
              tables={streams}
              error={errors.streams ?? null}
              taken={taken}
              selected={tables}
              max={MAX_TABLES}
              where={nsLabel?.toLowerCase() ?? 'connection'}
              onChange={setTables}
            />
          )}
          {tables.length > 0 && (
            <label>
              <span>
                Destination connection<span aria-hidden="true"> *</span>
              </span>
              <Select
                required
                value={destConnId}
                disabled={!connectorsLoaded}
                loading={connectionsLoading ? 'Loading connections…' : undefined}
                placeholder="Select a connection…"
                options={destConns.map(destOption)}
                onChange={selectDest}
              />
            </label>
          )}
          {tables.length > 0 && destConnId && !hasTarget && (
            <span className="muted small">Each table is written under its own name.</span>
          )}
          {tables.length > 0 && destConnId && hasTarget && (
            <TargetFields
              noTable
              schema={targetSchema}
              namespaceLabel={destNsInfo?.label ?? ''}
              namespace={targetNamespace}
              namespaceLocked={Boolean(destFixedNs)}
              namespaces={destNamespaces}
              namespacesLoading={destNamespaces === null && !errors.destination}
              creatable={Boolean(destNsInfo?.creatable)}
              nameLimit={limit}
              missing={nsMissing}
              creating={creatingNs}
              createError={createNsError}
              onNamespace={setDestNsEdit}
              destinationName={destConn?.name ?? ''}
              onCreateNamespace={createDestNamespace}
              options={targetOptions}
              onOption={(key, value) => setTargetOptionsEdit((edits) => ({ ...edits, [key]: value }))}
            />
          )}
        </>
      )}
      {step === 1 && options && (
        <BehaviorStep
          options={options}
          readStrategy={readStrategy}
          writeMode={writeMode}
          deleteStrategy={deleteStrategy}
          typeChange={typeChange}
          cursorColumn={cursorColumn}
          cursorColumns={cursors.map((c) => c.column)}
          cursorLabels={Object.fromEntries(
            cursors.map((c) => [c.column, cursorLabel(c.column, c.count, tables.length)]),
          )}
          cursorLoading={
            reading
              ? `Reading ${answered.toLocaleString('en-US')} of ${tables.length.toLocaleString('en-US')} tables…`
              : undefined
          }
          cursorUnread={
            unreadWhy && !unreadWhy.ok
              ? {
                  text: `The columns of ${unread.length.toLocaleString('en-US')} of ${tables.length.toLocaleString('en-US')} ${tables.length === 1 ? 'table' : 'tables'} could not be read: ${unreadWhy.error}.`,
                  onRetry: () => retrySchemas(unread),
                }
              : undefined
          }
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
      {step === 2 && options && (
        <>
          <ScheduleFields
            options={options}
            scheduleType={scheduleType}
            intervalSeconds={intervalSeconds}
            slaSeconds={slaSeconds}
            minIntervalSeconds={minIntervalSeconds}
            timed={timed}
            onScheduleType={setScheduleType}
            onInterval={setIntervalSeconds}
            onSla={setSlaSeconds}
            onMinInterval={setMinIntervalSeconds}
            onTimed={setTimed}
          />
          <RunTimeoutField options={options} seconds={runTimeoutSeconds} onChange={setRunTimeoutSeconds} />
          <RetryFields
            retries={maxRetries}
            delaySeconds={retryDelaySeconds}
            onRetries={setMaxRetries}
            onDelay={setRetryDelaySeconds}
          />
        </>
      )}

      {step === 3 && ready && (
        <>
          {/* Always here: the counts change as checks answer, and a status that mounts with its
              text in it may not be announced. */}
          <p className="many-summary" role="status">
            {rows.length.toLocaleString('en-US')} {rows.length === 1 ? 'table' : 'tables'}:{' '}
            {pass
              ? `${count('created').toLocaleString('en-US')} created, ${count('failed').toLocaleString('en-US')} failed, ${count('out').toLocaleString('en-US')} left out`
              : `${count('ready').toLocaleString('en-US')} ready, ${count('out').toLocaleString('en-US')} left out${checking > 0 ? `, ${checking.toLocaleString('en-US')} checking` : ''}`}
          </p>
          {!pass && unchecked && (
            <p className="muted small">
              Pre-flight validation could not run — the server will validate on create.
            </p>
          )}
          <ManyReview rows={rows} onRetrySchema={retrySchema} />
          {!pass && lossTables.length > 0 && (
            <DataLossByTable tables={lossTables}>
              <label className="toggle-field">
                I accept this data loss. It is recorded with my name in the audit log.
                <span className="switch">
                  <input
                    type="checkbox"
                    role="switch"
                    aria-label="Accept the data loss"
                    checked={lossAccepted}
                    onChange={(e) => setLossAcceptedFor(e.target.checked ? lossKey : null)}
                  />
                  <span className="track" aria-hidden>
                    <span className="knob" />
                  </span>
                </span>
              </label>
            </DataLossByTable>
          )}
          {!pass && scheduled && readyRows.length > 0 && (
            <p className="muted small">
              {readyRows.length === 1
                ? '1 first run will queue as soon as the pipeline is created, and run when a worker is free.'
                : `${readyRows.length.toLocaleString('en-US')} first runs will queue as soon as the pipelines are created, and run ${atATime === null ? 'as workers are free' : `at most ${atATime.toLocaleString('en-US')} at a time`}.`}
            </p>
          )}
        </>
      )}

      <div className="actions">
        {step < STEPS.length - 1 && (
          <button type="submit" disabled={Boolean(why)} aria-describedby={why ? 'wizard-why' : undefined}>
            Next
          </button>
        )}
        {step === STEPS.length - 1 && (!pass || creating) && (
          <button
            type="submit"
            disabled={Boolean(why) || creating}
            aria-describedby={why ? 'wizard-why' : undefined}
          >
            <BusyLabel busy={creating} doing="Creating…">
              {readyRows.length === 1
                ? 'Create 1 pipeline'
                : `Create ${readyRows.length.toLocaleString('en-US')} pipelines`}
            </BusyLabel>
          </button>
        )}
        {pass && !creating && <button type="submit">Done</button>}
        {pass && !creating && failed.length > 0 && (
          <button type="button" className="link" onClick={() => void createRows(failed, true)}>
            Retry failed
          </button>
        )}
        {step > 0 && !pass && (
          <button type="button" className="link" onClick={() => goTo(step - 1)}>
            Back
          </button>
        )}
        {pass && !creating && madeNothing && (
          <button type="button" className="link" onClick={undoPass}>
            Back
          </button>
        )}
        {!pass && (
          <button
            type="button"
            className="link"
            onClick={() => {
              clearManyDraft(owner)
              onCancel()
            }}
          >
            Cancel
          </button>
        )}
      </div>
      {why && (
        <p id="wizard-why" className="muted small wizard-why">
          {why}
        </p>
      )}
    </form>
  )
}
