import { behaviorName } from '../lib/behaviorTags'
import { useEffect, useState } from 'react'
import {
  api,
  type CatalogOptions,
  type ConnectorCatalogEntry,
  type DataLoss,
  type Pipeline,
  type ReadOptions,
  type UniqueKey,
} from '../api/client'
import { noRowCapOf } from '../wizard/behavior'
import {
  CHANGE_READS,
  deleteStrategyInvalidReason,
  noDeletesReason,
  writeModeInvalidReason,
} from '../wizard/matrix'
import BehaviorStep from '../wizard/BehaviorStep'
import KeyStep from '../wizard/KeyStep'
import ReadOptionFields from '../wizard/ReadOptionFields'
import {
  describeReadOptions,
  editableReadSchema,
  readOptionProblem,
  shownReadOptions,
} from '../wizard/readOptions'
import { TargetOptionField } from '../wizard/TargetFields'
import {
  changedTargetOptions,
  editableTargetSchema,
  shownTargetOptions,
  targetOptionFields,
  type TargetOptions,
} from '../lib/targetOptions'
import RouteLabel from './RouteLabel'
import { writesToText } from '../lib/target'
import ScheduleFields, { RetryFields, RunTimeoutField } from './ScheduleFields'
import {
  ROW_CAP_REFUSED,
  buildScheduleConfig,
  retryProblem,
  timedFromConfig,
  timedProblem,
} from '../lib/schedule'
import { useToast } from '../toast/ToastContext'
import { useInvalidFields } from '../lib/invalidFields'
import { loadFailed } from '../lib/errors'
import { useCan } from '../auth/permissions'
import { columnsChoice, copiedColumns, toggled } from '../lib/columns'
import { fromBeginningText } from '../lib/restart'
import {
  CHANGE_READ_NEEDS_KEY,
  MERGE_WARNING,
  OVERRIDE_KEY,
  keyMarkOf,
  ROW_CAP_NEEDS_KEY,
  sameKey,
  unverifiedKey,
  unverifiedTitle,
} from '../lib/key'
import { shortWhen } from '../lib/runs'
import { unaccepted } from '../lib/dataLoss'
import { useLatestRequest } from '../lib/latest'
import { DataLossAccept, DataLossReview } from './DataLoss'
import ErrorText from './ErrorText'
import BusyLabel from './BusyLabel'

// How long the form waits after the last ticked box before it asks what the change would lose.
const LOSS_CHECK_WAIT_MS = 400

// No connector catalog yet: one array, as in Wizard.tsx.
const NO_STRATEGIES: string[] = []

interface Props {
  pipeline: Pipeline
  onSaved: () => void
  onCancel: () => void
}

// Renders the create wizard's own Behavior and Schedule controls so editing looks and
// behaves identically to creating.
export default function PipelineEditForm({ pipeline, onSaved, onCancel }: Props) {
  const toast = useToast()
  // Reading the table's columns needs connections:use, which pipelines:update doesn't imply
  // (#177). Without it the read strategy, key and cursor stay as saved; the rest can change.
  const can = useCan()
  const canReadColumns = can('connections:use')
  const [options, setOptions] = useState<CatalogOptions | null>(null)
  const [connectors, setConnectors] = useState<ConnectorCatalogEntry[]>([])
  const [columns, setColumns] = useState<Record<string, string>>({})
  const [schemaNotices, setSchemaNotices] = useState<string[]>([])
  const [sourceKey, setSourceKey] = useState<string[]>([])
  // The keys the source vouches for (#580); null until the schema answers and for a source that
  // declares none. And whether the table is a view, of which no key can be checked.
  const [uniqueKeys, setUniqueKeys] = useState<UniqueKey[] | null>(null)
  const [isView, setIsView] = useState(false)
  const [notNull, setNotNull] = useState<string[]>([])
  // As in the wizard: the only columns the source can follow, null for any; with one, it is the cursor.
  const [cursorColumns, setCursorColumns] = useState<string[] | null>(null)
  // The table can't be read by CDC though its source can (a folder that isn't a Delta table).
  const [noCdc, setNoCdc] = useState(false)
  // The schema answered: until then, as when it can't be read, no other read strategy can be checked.
  const [schemaKnown, setSchemaKnown] = useState(false)

  const [name, setName] = useState(pipeline.name)
  const [description, setDescription] = useState(pipeline.description ?? '')
  const [readStrategy, setReadStrategy] = useState(pipeline.read_strategy)
  const [cursorColumn, setCursorColumn] = useState(
    (pipeline.read_config as { cursor_column?: string } | null)?.cursor_column ?? '',
  )
  const [writeMode, setWriteMode] = useState(pipeline.write_mode)
  const [deleteStrategy, setDeleteStrategy] = useState(pipeline.delete_strategy)
  const [typeChange, setTypeChange] = useState(pipeline.type_change)
  const [lineage, setLineage] = useState<string[]>(pipeline.lineage_columns ?? [])
  const [primaryKey, setPrimaryKey] = useState<string[]>(pipeline.primary_key_columns)
  const [scheduleType, setScheduleType] = useState(pipeline.schedule_type)
  const cfg = pipeline.schedule_config as {
    interval_seconds?: number
    sla_seconds?: number
    min_interval_seconds?: number
  } | null
  const [intervalSeconds, setIntervalSeconds] = useState(cfg?.interval_seconds ?? 900)
  const [slaSeconds, setSlaSeconds] = useState(cfg?.sla_seconds ?? 3600)
  const [minIntervalSeconds, setMinIntervalSeconds] = useState(cfg?.min_interval_seconds ?? 60)
  const [timed, setTimed] = useState(() =>
    timedFromConfig(pipeline.schedule_type === 'TIME_OF_DAY' ? pipeline.schedule_config : null),
  )
  const [runTimeoutSeconds, setRunTimeoutSeconds] = useState(pipeline.run_timeout_seconds ?? null)
  const [maxRowsPerRun, setMaxRowsPerRun] = useState(pipeline.max_rows_per_run ?? null)
  const [invalidField, reportInvalid] = useInvalidFields()
  const [rowCapInvalid, setRowCapInvalid] = useState(false)
  const [maxRetries, setMaxRetries] = useState(pipeline.max_retries)
  const [retryDelaySeconds, setRetryDelaySeconds] = useState(pipeline.retry_delay_seconds)
  // The read settings the user changed, of those an existing pipeline may change (x-editable).
  const [readOptionsEdit, setReadOptionsEdit] = useState<ReadOptions>({})
  // The destination's choices the user changed, of those an existing pipeline may change.
  const [targetOptionsEdit, setTargetOptionsEdit] = useState<TargetOptions>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    void api
      .catalogOptions()
      .then(setOptions)
      .catch((e) => setError(loadFailed('options', e)))
    void api
      .catalogConnectors()
      .then(setConnectors)
      .catch((e) => setError(loadFailed('the connector catalog', e)))
  }, [])

  // How the source reads the stream (a folder's file settings): fixed once the pipeline exists, like
  // its route, and the columns are read with them; only an x-editable one (how new files are found)
  // can change, and it decides no columns.
  const savedReadOptions = (pipeline.read_config as { options?: ReadOptions } | null)?.options
  const savedCursor = (pipeline.read_config as { cursor_column?: string } | null)?.cursor_column
  // The route is locked, so the schema is fetched once for the PK picker and cursor list.
  useEffect(() => {
    if (!canReadColumns) return
    void api
      .streamSchema(
        pipeline.source_connection_id,
        pipeline.stream,
        (pipeline.read_config as { namespace?: string } | null)?.namespace,
        savedReadOptions,
        pipeline.id,
      )
      .then((s) => {
        setColumns(s.columns)
        setSourceKey(s.primary_key)
        setUniqueKeys(s.unique_keys ?? null)
        setIsView(s.view ?? false)
        setNotNull(s.not_null)
        setCursorColumns(s.cursor_columns ?? null)
        setNoCdc(s.cdc === false)
        setSchemaKnown(true)
        // A saved key or cursor naming a column the table no longer has can't be seen in the
        // column list, so it couldn't be unticked and saved fine; every later run then ended
        // CONFIG_ERROR. Drop it and say so, which also blocks Save until a valid one is picked.
        const notices: string[] = []
        const goneKey = pipeline.primary_key_columns.filter((c) => !Object.hasOwn(s.columns, c))
        if (goneKey.length > 0) {
          setPrimaryKey((pk) => pk.filter((c) => Object.hasOwn(s.columns, c)))
          notices.push(
            `Primary key column ${goneKey.join(', ')} no longer exists in ${pipeline.stream} and was deselected. Pick the new key.`,
          )
        }
        const followable = (c: string) =>
          Object.hasOwn(s.columns, c) && (s.cursor_columns == null || s.cursor_columns.includes(c))
        if (pipeline.read_strategy === 'INCREMENTAL' && savedCursor && !followable(savedCursor)) {
          setCursorColumn((c) => (followable(c) ? c : ''))
          notices.push(
            !Object.hasOwn(s.columns, savedCursor)
              ? `Cursor column ${savedCursor} no longer exists in ${pipeline.stream} and was cleared. Pick another.`
              : s.cursor_columns?.length === 0
                ? `${pipeline.stream} can no longer be read incrementally, so cursor column ${savedCursor} was cleared. Pick another read strategy.`
                : `${pipeline.stream} can be read incrementally only by ${s.cursor_columns?.join(', ')}, so cursor column ${savedCursor} was cleared.`,
          )
        }
        // A pipeline saved with CDC on a table without a change feed (the edit form used to offer
        // it): its strategy is hidden now and blocks Save, so say why.
        if (pipeline.read_strategy === 'CDC' && s.cdc === false) {
          notices.push(
            `${pipeline.stream} has no change feed (it isn't a Delta table), so it can't be read by CDC. Pick another read strategy.`,
          )
        }
        setSchemaNotices(notices)
      })
      .catch((e) => setError(loadFailed('the source schema', e)))
    // The saved key and cursor are compared once, as loaded; later edits are the user's.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pipeline.source_connection_id, pipeline.stream])

  // Each end's connector and name come with the pipeline: pipelines:update doesn't imply listing
  // connections (#138).
  const sourceConnector = connectors.find((c) => c.role === 'source' && c.name === pipeline.source_connector)
  const destConnector = connectors.find(
    (c) => c.role === 'destination' && c.name === pipeline.destination_connector,
  )
  // Stable without a memo: the catalog entry's own array, or the one empty array.
  const supportedRead = sourceConnector?.supported_strategies ?? NO_STRATEGIES
  // A pipeline saved with no read settings (through the API) still has the ones it may change.
  const readSchema = sourceConnector?.read_schema ?? undefined
  const editableRead = readSchema ? editableReadSchema(readSchema) : null
  // The destination's choices an existing pipeline may change (SQL Server's lock): as saved, a
  // pipeline made before a choice existed showing its default, which is what its runs use.
  const targetSchema = editableTargetSchema(destConnector?.target_schema)
  const editableTarget = targetOptionFields(targetSchema)
  const savedTarget = pipeline.target_config ?? {}
  const targetValues = shownTargetOptions(targetSchema, { ...savedTarget, ...targetOptionsEdit })
  const targetChanged = changedTargetOptions(destConnector?.target_schema, savedTarget, targetOptionsEdit)
  const readValues = readSchema
    ? shownReadOptions(readSchema, { ...savedReadOptions, ...readOptionsEdit })
    : {}

  // No cursor columns at all: the table can't be followed (a Delta table with no column
  // that orders).
  const noIncremental = cursorColumns?.length === 0
  const readReason = (rs: string) => {
    // Without the table's schema no other strategy can be checked (CDC needs a change feed,
    // INCREMENTAL a cursor), so the saved one stays: for a role that can't read it, and until it
    // has loaded, or if it failed to. A pick made before it arrived could otherwise be saved.
    if (!schemaKnown && rs !== pipeline.read_strategy)
      return canReadColumns ? "the table's schema hasn't loaded" : "your role can't read this table"
    if (supportedRead.length && !supportedRead.includes(rs))
      return `source doesn't support ${behaviorName(rs)}`
    if (rs === 'CDC' && noCdc) return 'this table has no change feed to read'
    if (CHANGE_READS.includes(rs) && keyKind !== null) return CHANGE_READ_NEEDS_KEY
    return rs === 'INCREMENTAL' && noIncremental ? "this table can't be read incrementally" : null
  }
  const writeReason = (m: string) => {
    if (destConnector && !destConnector.supported_write_modes?.includes(m))
      return `destination doesn't support ${behaviorName(m)}`
    return options ? writeModeInvalidReason(m, readStrategy, options.constraints) : null
  }
  const deleteReason = (d: string) => {
    if (destConnector && !destConnector.supported_delete_strategies?.includes(d))
      return `destination doesn't support ${behaviorName(d)}`
    const noDeletes = noDeletesReason(d, readStrategy, sourceConnector)
    if (noDeletes) return noDeletes
    return options ? deleteStrategyInvalidReason(d, readStrategy, writeMode, options.constraints) : null
  }

  // Only valid options are offered, so a selection can end up pointing at one that is no
  // longer on screen — which would block Save with nothing visible to explain it. Move it
  // to something still offered. writeMode is a dependency because delete handling narrows
  // on it.
  useEffect(() => {
    if (!options) return
    if (writeReason(writeMode)) {
      const ok = options.write_modes.find((m) => !writeReason(m.value))
      // Deliberate: the correction depends on options that arrive asynchronously, so it
      // can't live only in the change handlers (see "Wizard and forms" in web/CLAUDE.md).
      // eslint-disable-next-line react-hooks/set-state-in-effect
      if (ok) setWriteMode(ok.value)
    }
    if (deleteReason(deleteStrategy)) {
      const ok = options.delete_strategies.find((d) => !deleteReason(d.value))
      if (ok) setDeleteStrategy(ok.value)
    }
    // destConnector is a dependency because it only exists once the connector catalog has
    // loaded, which can be after the options; sourceConnector too.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [readStrategy, writeMode, options, destConnector, sourceConnector])

  const togglePk = (col: string) =>
    setPrimaryKey((pk) => (pk.includes(col) ? pk.filter((c) => c !== col) : [...pk, col]))

  const pkChanged = !sameKey(primaryKey, pipeline.primary_key_columns)
  // A source that declares keys (#580) offers them to choose from, and columns ticked by hand in
  // their place only to someone who may override one. The form starts on whichever the saved key
  // is: a pipeline on columns of its own stays editable, since locking it would rewrite its key on
  // the next save of anything, a rename included.
  const declared = uniqueKeys ?? []
  const mayOverride = can(OVERRIDE_KEY)
  const [ownEdit, setOwnEdit] = useState<boolean | null>(null)
  const ownKey = ownEdit ?? !declared.some((k) => sameKey(k.columns, pipeline.primary_key_columns))
  const chosenKey = declared.findIndex((k) => sameKey(k.columns, primaryKey))
  // Any other source: locked only when the pipeline already uses the source's own key, so locking
  // changes nothing.
  const keyLocked =
    uniqueKeys !== null
      ? declared.length > 0 && !ownKey
      : sourceKey.length > 0 && sameKey(sourceKey, pipeline.primary_key_columns)
  const keyDiffers = uniqueKeys === null && sourceKey.length > 0 && !keyLocked
  // A key the source can't prove unique is saved only once accepted: the pipeline's own record
  // covers the key it was given for, and any other is accepted here.
  const stored = pipeline.unverified_key ?? null
  // Until the schema is read (or when it can't be: no `connections:use`, a failed request), the
  // pipeline's own record says what its key is, so nothing an accepted key rules out is offered.
  const keyKind = schemaKnown
    ? unverifiedKey(primaryKey, uniqueKeys, notNull)
    : stored !== null && sameKey(stored.columns, primaryKey)
      ? stored.kind
      : null
  // Rows per run is not offered with a key nobody could prove, nor for a source that can't stop
  // at a row count.
  const noRowCap = keyKind !== null ? ROW_CAP_NEEDS_KEY : noRowCapOf(sourceConnector)
  const keyStands =
    stored !== null && keyKind !== null && stored.kind === keyKind && sameKey(stored.columns, primaryKey)
  // The table has since declared the key the pipeline's acceptance was given for: the record is
  // withdrawn with this save, or it would go on refusing the change reads the form now offers.
  const keyProven = schemaKnown && keyKind === null && stored !== null && sameKey(stored.columns, primaryKey)
  const keyMark = keyMarkOf(keyKind, primaryKey, [])
  const [keyAcceptedFor, setKeyAcceptedFor] = useState<string | null>(null)
  const keyAccepted = keyKind !== null && keyAcceptedFor === keyMark
  const keyNeedsRole = keyKind === 'REPLACES_SOURCE_KEY' && !keyStands && !mayOverride

  const cursorChoices = canReadColumns
    ? (cursorColumns ?? Object.keys(columns))
    : savedCursor
      ? [savedCursor]
      : []
  const cursor = cursorColumn || (cursorColumns?.length === 1 ? cursorColumns[0] : '')
  // The columns copied as saved (#210); null for every one, any the source adds later too.
  const savedColumns = (pipeline.read_config as { columns?: string[] } | null)?.columns ?? null
  // What the user unticked, once they change a box; until then the saved choice stands.
  const [leftOutEdit, setLeftOutEdit] = useState<string[] | null>(null)
  const columnNames = Object.keys(columns)
  const leftOut = leftOutEdit ?? (savedColumns ? columnNames.filter((c) => !savedColumns.includes(c)) : [])
  // A key column can be the cursor too: each is listed once.
  const alwaysCopied = [
    ...new Set([...primaryKey, ...(readStrategy === 'INCREMENTAL' && cursor ? [cursor] : [])]),
  ]
  const copied = copiedColumns(columnNames, leftOut, alwaysCopied)
  // Blob Storage's payload mode reads each JSON row whole into one column: nothing to leave out.
  const wholeJson = savedReadOptions?.json_columns === 'payload'
  // Untouched, the saved list goes back as it was, with a new key or cursor added: rebuilt from the
  // columns the table has now, it would turn into "every column" once the source dropped the ones
  // left out.
  const columnsSent = wholeJson
    ? undefined
    : leftOutEdit !== null
      ? columnsChoice(columnNames, leftOut, alwaysCopied)
      : savedColumns
        ? [...savedColumns, ...alwaysCopied.filter((c) => !savedColumns.includes(c))]
        : undefined
  // Columns copied again after being left out: the rows already copied have none of their values.
  const copiedAgain = savedColumns && schemaKnown ? copied.filter((c) => !savedColumns.includes(c)) : []
  const [refill, setRefill] = useState(false)
  // A re-read fills them under MERGE, which updates a row it has; a full load re-reads every run
  // (REPLACE, only offered with it, rewrites every row). APPEND never touches a row it has.
  const offerRefill = copiedAgain.length > 0 && readStrategy !== 'FULL_LOAD' && writeMode === 'MERGE'
  const unfilled = copiedAgain.length > 0 && writeMode === 'APPEND'

  // The first unmet requirement but the data-loss check's, in the order the form shows its fields.
  const settingsBlocker = (): string | null => {
    if (!name.trim()) return 'Give the pipeline a name.'
    const read = readReason(readStrategy)
    if (read) return `Pick another read strategy: ${read}.`
    if (readStrategy === 'INCREMENTAL' && !cursor) return 'Pick a cursor column for INCREMENTAL.'
    if (readStrategy === 'INCREMENTAL' && !noRowCap && rowCapInvalid) return ROW_CAP_REFUSED
    const write = writeReason(writeMode)
    if (write) return `Pick another write mode: ${write}.`
    const del = deleteReason(deleteStrategy)
    if (del) return `Pick another delete handling: ${del}.`
    if (primaryKey.length === 0) return 'Pick at least one primary-key column.'
    if (keyNeedsRole)
      return "Using these columns in place of the table's declared key needs the permission to override a key."
    if (keyKind !== null && !keyStands && !keyAccepted) return 'Accept the unverified key to save.'
    const readSetting = editableRead ? readOptionProblem(editableRead, readValues) : null
    if (readSetting) return readSetting
    if (scheduleType === 'TIME_OF_DAY' && timedProblem(timed)) return timedProblem(timed)
    if (invalidField) return invalidField
    return retryProblem(maxRetries, retryDelaySeconds)
  }
  const settingsWhy = settingsBlocker()

  // The server keeps the fixed settings and the namespace; only what changed is sent.
  const readConfig = () => {
    const config: Record<string, unknown> = {}
    if (readStrategy === 'INCREMENTAL') config.cursor_column = cursor
    // A number's box left blank is not an edit: the pipeline keeps the value it has.
    const edited = Object.fromEntries(Object.entries(readOptionsEdit).filter(([, value]) => value !== ''))
    if (Object.keys(edited).length > 0) config.options = edited
    if (columnsSent) config.columns = columnsSent
    return Object.keys(config).length > 0 ? config : null
  }

  // A changed key or a changed list of copied columns can make a column lose data at the
  // destination (#264): pre-flight is asked what this edit would lose before it is saved, as the
  // wizard asks before a create. Any other edit loses nothing new and asks nothing.
  const sameColumns =
    JSON.stringify([...(columnsSent ?? [])].sort()) === JSON.stringify([...(savedColumns ?? [])].sort()) &&
    (columnsSent === undefined) === (savedColumns === null)
  const lossBody =
    (pkChanged || !sameColumns) && schemaKnown && settingsWhy === null
      ? {
          pipeline_id: pipeline.id,
          source_connection_id: pipeline.source_connection_id,
          destination_connection_id: pipeline.destination_connection_id,
          stream: pipeline.stream,
          read_strategy: readStrategy,
          write_mode: writeMode,
          delete_strategy: deleteStrategy,
          primary_key_columns: primaryKey,
          ...(keyKind !== null && { accept_unverified_key: keyKind }),
          // As the save leaves it: the fixed settings and the namespace as stored.
          read_config: {
            ...(pipeline.read_config ?? {}),
            cursor_column: undefined,
            columns: undefined,
            ...readConfig(),
            ...(savedReadOptions && {
              options: { ...savedReadOptions, ...(readConfig()?.options as ReadOptions | undefined) },
            }),
          },
          target_config: pipeline.target_config,
          type_change: typeChange,
          lineage_columns: lineage,
        }
      : null
  const lossKey = lossBody && JSON.stringify(lossBody)
  const beginLossCheck = useLatestRequest()
  const [lossCheck, setLossCheck] = useState<{
    key: string
    losses: DataLoss[]
    // Why the check could say nothing: it is advisory, as the wizard's is, and the save goes on.
    warning: string | null
  } | null>(null)
  useEffect(() => {
    if (!lossBody || !lossKey) return
    const key = lossKey
    const isCurrent = beginLossCheck()
    // Several boxes ticked one after another are one question.
    const wait = window.setTimeout(() => {
      api
        .validatePipeline(lossBody)
        .then((result) => {
          if (!isCurrent()) return
          const warning = result.valid ? null : `The check before saving found: ${result.errors.join('; ')}`
          setLossCheck({ key, losses: result.data_loss ?? [], warning })
        })
        .catch(() => {
          if (isCurrent())
            setLossCheck({
              key,
              losses: [],
              warning:
                'The data-loss check could not run. A run stops on any column that loses data, until that is accepted.',
            })
        })
    }, LOSS_CHECK_WAIT_MS)
    return () => window.clearTimeout(wait)
    // `lossKey` is `lossBody` as text: the body is a new object on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lossKey])
  const lossAnswer = lossCheck !== null && lossCheck.key === lossKey ? lossCheck : null
  // Only what nobody accepted: a loss the pipeline's record covers is not asked for again.
  const newLosses = unaccepted(lossAnswer?.losses ?? [], pipeline.data_loss_acknowledged)
  // Accepted for this request and this very list, as in the wizard.
  const lossMark = lossKey !== null ? `${lossKey}\u0000${JSON.stringify(newLosses)}` : null
  const [lossAcceptedFor, setLossAcceptedFor] = useState<string | null>(null)
  const lossAccepted = lossMark !== null && lossAcceptedFor === lossMark

  // So a disabled Save says why (as `Wizard.tsx:blocker`).
  const why =
    settingsWhy ??
    (lossKey !== null && lossAnswer === null
      ? 'Checking what this change loses at the destination.'
      : null) ??
    (newLosses.length > 0 && !lossAccepted ? 'Accept the data loss to save.' : null)

  const save = async () => {
    // Enter in a field submits the form whatever the button's state.
    if (busy || why) return
    setError(null)
    setBusy(true)
    try {
      await api.updatePipeline(pipeline.id, {
        ...(targetChanged && { target_config: targetChanged }),
        name: name.trim(),
        description: description.trim() ? description : null,
        read_strategy: readStrategy,
        read_config: readConfig(),
        write_mode: writeMode,
        delete_strategy: deleteStrategy,
        type_change: typeChange,
        lineage_columns: lineage,
        primary_key_columns: primaryKey,
        // Only an acceptance given here: the pipeline's own stays with its key, and goes with it.
        ...(keyKind !== null && !keyStands && { accept_unverified_key: keyKind }),
        ...(keyProven && { accept_unverified_key: null }),
        // The losses this edit's check named, accepted here.
        ...(newLosses.length > 0 && lossAccepted && { acknowledged_data_loss: newLosses }),
        schedule_type: scheduleType,
        schedule_config: buildScheduleConfig(scheduleType, {
          intervalSeconds,
          slaSeconds,
          minIntervalSeconds,
          timed,
        }),
        // null puts the pipeline back on the deployment's default.
        run_timeout_seconds: runTimeoutSeconds,
        // Cleared with a change to a strategy it doesn't apply to, which the server refuses it on.
        max_rows_per_run: readStrategy === 'INCREMENTAL' && !noRowCap ? maxRowsPerRun : null,
        max_retries: maxRetries,
        retry_delay_seconds: retryDelaySeconds,
      })
      toast.success(`${name}: pipeline updated`)
      if (offerRefill && refill) {
        // Saved already: a run that started in between refuses the restart, which is then set from
        // the pipeline's page once it ends.
        await api
          .setRestart(pipeline.id, { from: 'start' })
          .catch((err) =>
            toast.error(
              `${name}: saved, but not set to restart from the beginning: ${err instanceof Error ? err.message : err}. Restart it from its page.`,
            ),
          )
      }
      onSaved()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save pipeline')
    } finally {
      setBusy(false)
    }
  }

  return (
    <form
      className="card form wizard full"
      noValidate
      onSubmit={(e) => {
        e.preventDefault()
        void save()
      }}
    >
      <div className="field">
        <span>Route · can't be changed</span>
        <RouteLabel
          from={{
            connection: pipeline.source_connection_name ?? '—',
            place: pipeline.reads_from ? writesToText(pipeline.reads_from) : pipeline.stream,
          }}
          to={{
            connection: pipeline.destination_connection_name ?? '—',
            place: pipeline.writes_to ? writesToText(pipeline.writes_to) : null,
          }}
        />
        {readSchema && savedReadOptions && (
          <span className="muted small">{describeReadOptions(readSchema, savedReadOptions)}</span>
        )}
      </div>
      {editableRead && (
        <ReadOptionFields
          schema={editableRead}
          values={readValues}
          onChange={(key, value) => setReadOptionsEdit((edits) => ({ ...edits, [key]: value }))}
        />
      )}

      {editableTarget.map(([key, prop]) => (
        <TargetOptionField
          key={key}
          name={key}
          prop={prop}
          value={targetValues[key]}
          onChange={(value) => setTargetOptionsEdit((edits) => ({ ...edits, [key]: value }))}
        />
      ))}

      {error && <ErrorText>{error}</ErrorText>}

      <label>
        Name
        <input value={name} maxLength={255} onChange={(e) => setName(e.target.value)} required />
      </label>
      <label>
        Description
        <input value={description} onChange={(e) => setDescription(e.target.value)} />
      </label>

      {!canReadColumns && (
        <p className="muted small" role="status">
          Your role can't read the columns of {pipeline.stream}: that needs “Browse tables and schemas through
          a connection's credentials”. The read strategy, the key and the cursor stay as saved; everything
          else can change.
        </p>
      )}

      {options && (
        <>
          {/* The three groups a pipeline's own page sorts these settings into. */}
          <h2 className="form-part">Behavior</h2>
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
            existing
          />
          <h2 className="form-part">Columns</h2>
          {canReadColumns ? (
            <KeyStep
              columns={columns}
              primaryKey={primaryKey}
              primaryKeyLocked={keyLocked}
              onTogglePk={togglePk}
              keyChoice={
                declared.length > 0 && (declared.length > 1 || mayOverride || ownKey)
                  ? {
                      declared,
                      chosen: ownKey || chosenKey < 0 ? 'own' : chosenKey,
                      ownOffered: mayOverride || ownKey,
                      onChoose: (c) => {
                        setOwnEdit(c === 'own')
                        if (c !== 'own') setPrimaryKey(declared[c].columns)
                      },
                    }
                  : undefined
              }
              keyWarning={
                keyKind !== null && !keyStands && !keyNeedsRole
                  ? {
                      kind: keyKind,
                      view: isView,
                      accepted: keyAccepted,
                      onAccept: (yes) => setKeyAcceptedFor(yes ? keyMark : null),
                    }
                  : undefined
              }
              copied={wholeJson ? undefined : copied}
              copyLocked={alwaysCopied}
              onToggleCopy={(col) => setLeftOutEdit(toggled(leftOut, col))}
              everyColumn={columnsSent === undefined}
            />
          ) : (
            <div className="key-field">
              <div className="label">Primary key — the dedup key</div>
              <p className="mono">{pipeline.primary_key_columns.join(', ')}</p>
            </div>
          )}
          {unfilled && (
            <p className="muted small" role="status">
              The rows already copied stay without {copiedAgain.join(', ')}: only Merge fills a row it already
              has.
            </p>
          )}
          {offerRefill && (
            <label className="toggle-field">
              Restart from the beginning after saving, so the rows already copied get {copiedAgain.join(', ')}
              . {fromBeginningText(readStrategy, deleteStrategy)}
              <span className="switch">
                <input
                  type="checkbox"
                  role="switch"
                  aria-label="Restart from the beginning after saving"
                  checked={refill}
                  onChange={(e) => setRefill(e.target.checked)}
                />
                <span className="track" aria-hidden>
                  <span className="knob" />
                </span>
              </span>
            </label>
          )}
          {schemaNotices.map((n) => (
            <p key={n} className="error small" role="status">
              {n}
            </p>
          ))}
          {keyStands && stored && (
            <p className="muted small" role="status">
              {unverifiedTitle(stored.kind, isView)}. {MERGE_WARNING} Accepted by {stored.by},{' '}
              {shortWhen(stored.at)}.
            </p>
          )}
          {keyNeedsRole && (
            <p className="error small" role="status">
              These columns stand in for a key the table declares, which Ferryman can't check. Saving them
              needs the permission to override a declared key (pipelines:override_key).
            </p>
          )}
          {keyDiffers && (
            <p className="muted small" role="status">
              This pipeline's key ({pipeline.primary_key_columns.join(', ')}) differs from the source's
              primary key ({sourceKey.join(', ')}). It is kept as it is; tick the source's columns to match
              it.
            </p>
          )}
          {pkChanged && (
            <p className="error small">
              Changing the primary key makes the next run create a unique index on the new key. If the
              destination table already holds duplicates on it, that run ends in CONFIG_ERROR until the data
              is cleaned up.
            </p>
          )}
          {lossAnswer?.warning && (
            <p className="muted small" role="status">
              {lossAnswer.warning}
            </p>
          )}
          {newLosses.length > 0 && (
            <DataLossReview losses={newLosses}>
              <DataLossAccept
                accepted={lossAccepted}
                onAccept={(yes) => setLossAcceptedFor(yes ? lossMark : null)}
              />
            </DataLossReview>
          )}

          <h2 className="form-part">Schedule</h2>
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
            onInvalid={reportInvalid}
          />
          <RunTimeoutField
            options={options}
            seconds={runTimeoutSeconds}
            onChange={setRunTimeoutSeconds}
            onInvalid={reportInvalid}
          />
          <RetryFields
            retries={maxRetries}
            delaySeconds={retryDelaySeconds}
            onRetries={setMaxRetries}
            onDelay={setRetryDelaySeconds}
            onInvalid={reportInvalid}
          />
        </>
      )}

      {/* Pinned to the window's foot while the form is taller than it: Save was three screens down. */}
      <div className="form-foot">
        <div className="actions">
          <button
            type="submit"
            disabled={busy || Boolean(why)}
            aria-describedby={why ? 'edit-why' : undefined}
          >
            <BusyLabel busy={busy} doing="Saving…">
              Save changes
            </BusyLabel>
          </button>
          <button type="button" className="link" onClick={onCancel}>
            Cancel
          </button>
        </div>
        {why && (
          <p id="edit-why" className="muted small wizard-why">
            {why}
          </p>
        )}
      </div>
    </form>
  )
}
