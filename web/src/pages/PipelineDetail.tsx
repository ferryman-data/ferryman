import { lazy, useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useCan, useCanOn } from '../auth/permissions'
import { Link, useNavigate, useParams } from 'react-router-dom'
import {
  api,
  type CatalogOptions,
  type Connection,
  type ConnectorCatalogEntry,
  type Pipeline,
  type ReadOptions,
  type RunStats,
  type Run,
} from '../api/client'
import RecordTotals from '../components/RecordTotals'
import { describeReadOptions } from '../wizard/readOptions'
import RunsTable from '../components/RunsTable'
import SchemaHistory from '../components/SchemaHistory'
import { EditIcon } from '../components/ActionIcons'
import Breadcrumb from '../components/Breadcrumb'
import PageState from '../components/PageState'
import PipelineDetailSkeleton, { ChartsSkeleton } from '../components/PipelineDetailSkeleton'
import PipelineActions from '../components/PipelineActions'
import { RestartButton, RestartNotice } from '../components/RestartPipeline'
import { DataLossNotice } from '../components/DataLoss'
import Pagination from '../components/Pagination'
import RouteLabel from '../components/RouteLabel'
import RefreshButton from '../components/RefreshButton'
import RunFilters from '../components/RunFilters'
import { useListParams } from '../lib/listParams'
import {
  filterStatuses,
  isActive,
  pipelineStatusClass,
  relativeTime,
  shortWhen,
  statusClass,
  statusLabel,
} from '../lib/runs'
import { nextRunText, retryText, rowCapText, runTimeoutText, scheduleText } from '../lib/schedule'
import { aDay, dayStart } from '../lib/days'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { dataLossKey } from '../lib/dataLoss'
import { useLatestRequest } from '../lib/latest'
import { canRestart } from '../lib/restart'
import { writesToText } from '../lib/target'
import { useNow } from '../lib/useNow'
import { usePolling } from '../lib/usePolling'
import { behaviorName, behaviorTagClass } from '../lib/behaviorTags'
import { unverifiedReason } from '../lib/key'
import { lineageNames } from '../lib/lineage'
import ErrorText from '../components/ErrorText'
import { describeTargetOptions } from '../lib/targetOptions'
import { BASELINE_RUNS, MIN_SECONDS, rated, slowdown, slowdownText, withRated } from '../lib/throughput'
import { ChartBoundary } from '../components/ErrorBoundary'
import Notice from '../components/Notice'
import Segmented from '../components/Segmented'

const RunCharts = lazy(() => import('../components/RunCharts'))

const HEALTH_WINDOW = 20
// The charts' window: enough runs to show a trend, few enough that each stays readable.
const CHART_WINDOW = 30
// The throughput chart's oldest run is compared with the rated runs before it: the latest rated
// runs are asked for apart, enough for that run's trend when every run charted is rated.
const RATED_WINDOW = CHART_WINDOW + BASELINE_RUNS
const FAILURES = new Set(['FAILED', 'CONFIG_ERROR'])
const CLOCK_MS = 15000
const RUN_ID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i

// Keyed on the id: the router reuses this component when only the id changes, which left the
// previous pipeline's data, page and filter on screen and let its late responses overwrite.
export default function PipelineDetail() {
  const { id } = useParams<{ id: string }>()
  return <PipelineDetailPage key={id} id={id} />
}

function PipelineDetailPage({ id }: { id: string | undefined }) {
  const can = useCan()
  const navigate = useNavigate()
  const [pipeline, setPipeline] = useState<Pipeline | null>(null)
  const canOn = useCanOn(pipeline ?? {})
  const [runs, setRuns] = useState<Run[] | null>(null)
  const [total, setTotal] = useState(0)
  // As on the Runs page: which page and filter the rows on screen answer.
  const [answered, setAnswered] = useState('')
  const url = useListParams()
  const { page, pageSize } = url
  const status = url.get('status')
  // The run history unless the address asks for the charts, as a job's page keeps its view.
  const asked = url.get('view')
  const view = asked === 'charts' ? 'charts' : asked === 'schema' ? 'schema' : 'runs'
  // Only runs queued from the first of these days to the end of the second.
  const from = aDay(url.get('from'))
  const to = aDay(url.get('to'))
  // One run alone, as the schema history opens the run that made a change: only an id names one,
  // in lower case as the API writes it, since the list opens the row whose id is the same.
  const oneRun = RUN_ID.test(url.get('run')) ? url.get('run').toLowerCase() : ''
  const asking = [page, pageSize, status, from, to, oneRun].join('|')
  const [options, setOptions] = useState<CatalogOptions | null>(null)
  const [connections, setConnections] = useState<Connection[]>([])
  // The health line's own window: the last runs, whatever the table below is filtered to.
  const [recent, setRecent] = useState<Run[] | null>(null)
  const [chartRuns, setChartRuns] = useState<Run[] | null>(null)
  const [ratedRuns, setRatedRuns] = useState<Run[] | null>(null)
  const [stats, setStats] = useState<RunStats | null>(null)
  const [error, setErrorFor, errors] = useErrorSlots()
  const beginRequest = useLatestRequest()
  const beginPipelineRequest = useLatestRequest()
  const beginHealthRequest = useLatestRequest()
  const beginChartRequest = useLatestRequest()
  const beginRatedRequest = useLatestRequest()
  const beginStatsRequest = useLatestRequest()

  // The charts' runs and the runs their trend is made of. Resolves once both have answered, for
  // the charts' Refresh; a failure is said in its own slot, as a load's is.
  const loadCharts = useCallback(() => {
    if (!id) return Promise.resolve()
    // Successful runs only: a failed run has no merge, and its counts stop part way.
    const chartCurrent = beginChartRequest()
    const charted = api
      .pipelineRuns(id, { status: ['SUCCEEDED'], limit: CHART_WINDOW })
      .then((p) => {
        if (!chartCurrent()) return
        setChartRuns(p.items)
        setErrorFor('charts', null)
      })
      .catch((e) => {
        if (chartCurrent()) setErrorFor('charts', loadFailed('the charts', e))
      })
    // The runs a trend is made of, however far back they are: a run that read rows and worked
    // long enough to be rated.
    const ratedCurrent = beginRatedRequest()
    const rated = api
      .pipelineRuns(id, { status: ['SUCCEEDED'], limit: RATED_WINDOW, minRows: 1, minSeconds: MIN_SECONDS })
      .then((p) => {
        if (!ratedCurrent()) return
        setRatedRuns(p.items)
        setErrorFor('trend', null)
      })
      .catch((e) => {
        if (ratedCurrent()) setErrorFor('trend', loadFailed('the throughput trend', e))
      })
    return Promise.all([charted, rated])
  }, [id, beginChartRequest, beginRatedRequest, setErrorFor])

  // Latest wins for each: polling overlaps with the reloads an action triggers.
  const loadPipeline = useCallback(() => {
    if (!id) return Promise.resolve()
    const pipelineCurrent = beginPipelineRequest()
    const read = api
      .getPipeline(id)
      .then((p) => {
        if (!pipelineCurrent()) return
        setPipeline(p)
        setErrorFor('pipeline', null)
      })
      .catch((e) => {
        if (pipelineCurrent()) setErrorFor('pipeline', loadFailed('this pipeline', e))
      })
    const healthCurrent = beginHealthRequest()
    const health = api
      .pipelineRuns(id, { limit: HEALTH_WINDOW })
      .then((p) => {
        if (!healthCurrent()) return
        setRecent(p.items)
        setErrorFor('health', null)
      })
      .catch((e) => {
        if (healthCurrent()) setErrorFor('health', loadFailed('recent runs', e))
      })
    const charts = loadCharts()
    const statsCurrent = beginStatsRequest()
    const totals = api
      .pipelineStats(id)
      .then((s) => {
        if (!statsCurrent()) return
        setStats(s)
        setErrorFor('stats', null)
      })
      .catch((e) => {
        if (statsCurrent()) setErrorFor('stats', loadFailed('the totals', e))
      })
    return Promise.all([read, health, charts, totals])
  }, [id, beginPipelineRequest, beginHealthRequest, beginStatsRequest, loadCharts, setErrorFor])

  const loadRuns = useCallback(() => {
    if (!id) return Promise.resolve()
    const isCurrent = beginRequest()
    const asked = oneRun
      ? // Another pipeline's run is none of this one's.
        api
          .getRun(oneRun)
          .then((r) => (r.pipeline_id === id ? { items: [r], total: 1 } : { items: [], total: 0 }))
      : api.pipelineRuns(id, {
          limit: pageSize,
          offset: (page - 1) * pageSize,
          status: filterStatuses(status),
          queuedAfter: from ? dayStart(from) : undefined,
          queuedBefore: to ? dayStart(to, 1) : undefined,
        })
    return asked
      .then((p) => {
        if (!isCurrent()) return
        setRuns(p.items)
        setTotal(p.total)
        setErrorFor('runs', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('runs', loadFailed('runs', e))
      })
      .finally(() => {
        if (isCurrent()) setAnswered(asking)
      })
  }, [id, page, pageSize, status, from, to, oneRun, asking, beginRequest, setErrorFor])

  // Separate effects: paging or filtering refetches only the runs.
  useEffect(() => {
    void loadPipeline()
  }, [loadPipeline])
  useEffect(() => {
    void loadRuns()
  }, [loadRuns])
  // The route's names come with the pipeline (#138); the connections are listed only to link an
  // end to its edit page, for someone who may update connections and use that one.
  const canEditConnections = can('connections:update')
  useEffect(() => {
    if (canEditConnections)
      api
        .listConnections()
        .then(setConnections)
        .catch((e) => setErrorFor('connections', loadFailed('connections', e)))
    api
      .catalogOptions()
      .then(setOptions)
      .catch((e) => setErrorFor('options', loadFailed('filter options', e)))
  }, [canEditConnections, setErrorFor])

  // How a folder's files are read is named by the source connector's read schema, and a
  // destination's own choices (Snowflake's names) by its target schema, which only a pipeline
  // with such settings needs.
  const readOptions = (pipeline?.read_config as { options?: ReadOptions } | null)?.options
  const hasReadOptions = readOptions != null && Object.keys(readOptions).length > 0
  const hasTargetOptions = Object.keys(pipeline?.target_config ?? {}).some(
    (k) => k !== 'namespace' && k !== 'table',
  )
  const [connectors, setConnectors] = useState<ConnectorCatalogEntry[] | null>(null)
  useEffect(() => {
    if (!hasReadOptions && !hasTargetOptions) return
    api
      .catalogConnectors()
      .then(setConnectors)
      .catch((e) =>
        setErrorFor('connectors', loadFailed(hasReadOptions ? 'the file settings' : 'the naming choice', e)),
      )
  }, [hasReadOptions, hasTargetOptions, setErrorFor])

  // Which of the source's columns are left out (#286): the pipeline carries only the ones it
  // copies, so the rest are read from the source, when someone who may use it asks.
  const [compared, setCompared] = useState<{ busy: boolean; said: string; failed?: boolean }>({
    busy: false,
    said: '',
  })
  // Whether this viewer may use the source connection is the server's `usable`: a restricted
  // one is refused to a role that holds connections:use, and a button that always fails is no
  // offer. Asked only for a pipeline that names its columns.
  const sourceId = pipeline?.source_connection_id
  const namesColumns = (pipeline?.read_config as { columns?: string[] } | null)?.columns != null
  const mayUse = can('connections:use')
  const [sourceUsable, setSourceUsable] = useState(false)
  useEffect(() => {
    if (!sourceId || !namesColumns || !mayUse) return
    let live = true
    api
      .getConnection(sourceId)
      .then((c) => {
        if (live) setSourceUsable(c.usable)
      })
      // No offer if it can't be told: the page has nothing else to say about it.
      .catch(() => {
        if (live) setSourceUsable(false)
      })
    return () => {
      live = false
    }
  }, [sourceId, namesColumns, mayUse])
  const compareWithSource = async (p: Pipeline, copied: string[]) => {
    setCompared({ busy: true, said: '' })
    try {
      const schema = await api.streamSchema(
        p.source_connection_id,
        p.stream,
        (p.read_config as { namespace?: string } | null)?.namespace,
        (p.read_config as { options?: ReadOptions } | null)?.options,
        // Without the pipeline's id: with it a folder's columns are the ones its last run saved,
        // and this asks what the source holds now.
      )
      const source = Object.keys(schema.columns)
      const leftOut = source.filter((c) => !copied.includes(c))
      const gone = copied.filter((c) => !Object.hasOwn(schema.columns, c))
      // A folder's columns can come from a sample of its files: a column only other files have
      // is then missing from the answer, not from the source.
      const where = schema.sampled ? 'the files sampled' : 'the source'
      const said = [
        schema.sampled ? "Read from a sample of the folder's files, not all of them." : '',
        `Copies ${(copied.length - gone.length).toLocaleString('en-US')} of the ${source.length.toLocaleString('en-US')} columns in ${where}.`,
        leftOut.length > 0 ? `Left out: ${leftOut.join(', ')}.` : 'None is left out.',
        gone.length > 0
          ? schema.sampled
            ? `Not in the files sampled: ${gone.join(', ')}.`
            : `No longer in the source: ${gone.join(', ')}.`
          : '',
      ]
      setCompared({ busy: false, said: said.filter(Boolean).join(' ') })
    } catch (e) {
      setCompared({ busy: false, failed: true, said: loadFailed("the source's columns", e) })
    }
  }

  const refresh = () => Promise.all([loadPipeline(), loadRuns()])

  const now = useNow(CLOCK_MS)
  const nextRun = pipeline?.next_run ?? null
  const due = nextRun != null && new Date(nextRun.at).getTime() <= now.getTime()

  // Follow a queued or running run without a reload; stops once none is in flight. A run that
  // is due is looked for too: the scheduler queues it on its next tick, and the page would
  // otherwise keep saying "due now" until a reload.
  usePolling(
    refresh,
    [...(runs ?? []), ...(recent ?? [])].some((r) => isActive(r.status)) ||
      (pipeline?.last_run != null && isActive(pipeline.last_run.status)) ||
      due,
  )

  const groupId = useId()
  // Each view's card has its own toolbar, so choosing a view takes the radio that was chosen, and
  // the focus on it, off the page: the focus goes to the chosen radio of the new toolbar, or the
  // arrow keys would stop at the first view they reach.
  const viewChosen = useRef(false)
  useLayoutEffect(() => {
    if (!viewChosen.current) return
    viewChosen.current = false
    document.querySelector<HTMLInputElement>('input[name="pipeline-view"]:checked')?.focus()
  }, [view])
  // Until the rated runs answer, or if they fail to, the trend is of the runs charted alone.
  const history = useMemo(
    () => (chartRuns ? withRated(chartRuns, ratedRuns ?? []) : null),
    [chartRuns, ratedRuns],
  )
  const slow = useMemo(() => (history ? slowdown(rated(history)) : null), [history])
  const editable = useMemo(() => new Set(connections.filter((c) => c.usable).map((c) => c.id)), [connections])

  // Without the error branch a failed fetch left this loading forever.
  if (!pipeline)
    return error ? (
      <PageState section={{ label: 'Pipelines', to: '/pipelines' }} error={error} />
    ) : (
      <PipelineDetailSkeleton />
    )

  const src = pipeline.source_connection_name ?? '—'
  const dst = pipeline.destination_connection_name ?? '—'
  // A restricted connection the user may not use is listed, but its edit page refuses a save.
  const editHref = (id: string) =>
    canEditConnections && editable.has(id) ? `/connections/${id}/edit` : undefined
  const cursor =
    pipeline.read_strategy === 'INCREMENTAL' && typeof pipeline.read_config?.cursor_column === 'string'
      ? pipeline.read_config.cursor_column
      : null
  // The columns copied as saved (#210); null for every one, any the source adds later too.
  const copiedColumns = (pipeline.read_config as { columns?: string[] } | null)?.columns ?? null
  const readSchema = connectors?.find(
    (c) => c.role === 'source' && c.name === pipeline.source_connector,
  )?.read_schema
  const targetSettings = describeTargetOptions(
    connectors?.find((c) => c.role === 'destination' && c.name === pipeline.destination_connector)
      ?.target_schema,
    pipeline.target_config ?? {},
  )
  // With one run, "0 of the last run failed" only repeats the last run's status beside it.
  const showTally = recent !== null && (recent.length > 1 || (!pipeline.last_run && recent.length > 0))

  // The part under the card, in its three views: what each card's toolbar starts and ends with.
  const viewTitle = (
    <h2 className="card-title">
      {view === 'runs' ? (
        'Run history'
      ) : view === 'schema' ? (
        'Schema history'
      ) : (chartRuns === null && errors.charts) || chartRuns?.length === 0 ? (
        'Charts'
      ) : chartRuns === null ? (
        <>
          <span className="visually-hidden">Loading charts…</span>
          <span className="skeleton sk-word" />
        </>
      ) : chartRuns.length === 1 ? (
        'Last successful run'
      ) : (
        `Last ${chartRuns.length} successful runs`
      )}
    </h2>
  )
  const viewChoice = (
    <div className="pager-filter list-view">
      <Segmented
        name="pipeline-view"
        ariaLabel="View"
        value={view}
        options={[
          { value: 'runs', label: 'Runs' },
          { value: 'charts', label: 'Charts' },
          { value: 'schema', label: 'Schema' },
        ]}
        onChange={(v) => {
          viewChosen.current = true
          url.set({ view: v === 'runs' ? null : v, run: null, page: null })
        }}
      />
    </div>
  )
  return (
    <div>
      <div className="page-head">
        {/* Title and status above, actions to the right, as on the list pages; the status sat
            among the action buttons before and read as one of them. */}
        <div className="titles">
          <Breadcrumb trail={[{ label: 'Pipelines', to: '/pipelines' }, { label: pipeline.name }]} />
          <span className="subtitle">
            <span className={pipelineStatusClass(pipeline.status)}>{statusLabel(pipeline.status)}</span>
            {pipeline.usable === false && (
              <>
                <span className="tag word restricted-tag">Restricted</span>
                <span className="muted small">
                  to teams you are not in: you can see it, not change or run it
                </span>
              </>
            )}
            {/* Active itself, and held: its connection is paused or disabled (#484). */}
            {pipeline.status === 'ACTIVE' && pipeline.held_by && (
              <>
                <span className={pipelineStatusClass(pipeline.held_by.state)}>
                  {statusLabel(pipeline.held_by.state)}
                </span>
                <span className="muted small">by {pipeline.held_by.connection_name}</span>
              </>
            )}
          </span>
        </div>
        {/* The two actions used most carry their names, at the end; the rest stay icons. */}
        <div className="row-actions">
          {canOn('pipelines:update') && canRestart(pipeline.read_strategy) && (
            <RestartButton pipeline={pipeline} onChanged={refresh} />
          )}
          <PipelineActions
            pipeline={pipeline}
            onChanged={refresh}
            onDeleted={() => navigate('/pipelines')}
            labeled
          >
            {canOn('pipelines:update') && (
              <Link to={`/pipelines/${pipeline.id}/edit`} className="btn-secondary">
                <EditIcon />
                Edit
              </Link>
            )}
          </PipelineActions>
        </div>
      </div>
      {error && <ErrorText>{error}</ErrorText>}

      <div className="card detail-card">
        <RestartNotice pipeline={pipeline} onChanged={refresh} />
        <DataLossNotice pipeline={pipeline} onChanged={refresh} />
        {slow && (
          <Notice tone="warn" title="Throughput anomaly">
            <p>{slowdownText(slow)}</p>
          </Notice>
        )}
        <RouteLabel
          from={{
            connection: src,
            place: pipeline.reads_from ? writesToText(pipeline.reads_from) : pipeline.stream,
            href: editHref(pipeline.source_connection_id),
          }}
          to={{
            connection: dst,
            place: pipeline.writes_to ? writesToText(pipeline.writes_to) : null,
            href: editHref(pipeline.destination_connection_id),
          }}
        />
        {/* Three groups, each a column of label and value: how it copies, which columns, when it
            runs. One grid of a dozen tiles had no order, and a long column name ran over the
            tile beside it. */}
        <div className="detail-groups">
          <section aria-labelledby={`${groupId}-behavior`}>
            <h2 id={`${groupId}-behavior`} className="label">
              Behavior
            </h2>
            <dl className="kv">
              <div>
                <dt>Read</dt>
                <dd>
                  <span className={behaviorTagClass(pipeline.read_strategy)}>
                    {behaviorName(pipeline.read_strategy)}
                  </span>
                </dd>
              </div>
              <div>
                <dt>Write</dt>
                <dd>
                  <span className={behaviorTagClass(pipeline.write_mode)}>
                    {behaviorName(pipeline.write_mode)}
                  </span>
                </dd>
              </div>
              <div>
                <dt>Delete</dt>
                <dd>
                  <span className={behaviorTagClass(pipeline.delete_strategy)}>
                    {behaviorName(pipeline.delete_strategy)}
                  </span>
                </dd>
              </div>
              <div>
                <dt>Type changes</dt>
                <dd>
                  <span className={behaviorTagClass(pipeline.type_change)}>
                    {behaviorName(pipeline.type_change)}
                  </span>
                </dd>
              </div>
              <div>
                <dt>Lineage columns</dt>
                <dd>
                  {pipeline.lineage_columns.length > 0
                    ? lineageNames(pipeline.lineage_columns).map((c) => (
                        <span key={c} className="tag fit">
                          {c}
                        </span>
                      ))
                    : 'None'}
                </dd>
              </div>
              {pipeline.read_strategy === 'INCREMENTAL' && pipeline.max_rows_per_run != null && (
                <div>
                  <dt>Rows per run</dt>
                  <dd>{rowCapText(pipeline.max_rows_per_run)}</dd>
                </div>
              )}
            </dl>
          </section>
          <section aria-labelledby={`${groupId}-columns`}>
            <h2 id={`${groupId}-columns`} className="label">
              Columns
            </h2>
            <dl className="kv">
              <div>
                <dt>Primary key</dt>
                <dd>
                  {pipeline.primary_key_columns.map((c) => (
                    <span key={c} className="tag accent fit">
                      {c}
                    </span>
                  ))}
                </dd>
              </div>
              {pipeline.unverified_key && (
                <div>
                  <dt>Key not verified</dt>
                  <dd>
                    <span className="muted small">
                      {unverifiedReason(pipeline.unverified_key.kind)}: rows that share it are merged.
                      Accepted by {pipeline.unverified_key.by}, {shortWhen(pipeline.unverified_key.at)}
                    </span>
                  </dd>
                </div>
              )}
              {cursor && (
                <div>
                  <dt>Cursor</dt>
                  <dd>
                    <span className="tag fit">{cursor}</span>
                  </dd>
                </div>
              )}
              {targetSettings.map((setting) => (
                <div key={setting.label}>
                  <dt>{setting.label}</dt>
                  <dd>{setting.value}</dd>
                </div>
              ))}
              <div>
                <dt>Copied</dt>
                <dd>
                  {copiedColumns ? `${copiedColumns.length.toLocaleString('en-US')} chosen` : 'Every column'}
                </dd>
              </div>
              {pipeline.data_loss_acknowledged.length > 0 && (
                <div>
                  <dt>Data loss accepted</dt>
                  <dd>
                    {pipeline.data_loss_acknowledged.map((loss) => (
                      <span key={dataLossKey(loss)} className="data-loss-accepted">
                        <span className="tag fit">{loss.column}</span>
                        <span className="muted small">
                          {loss.kind === 'FRACTION_CUT' ? 'seconds cut' : 'rounded'}, by {loss.by},{' '}
                          {shortWhen(loss.at)}
                        </span>
                      </span>
                    ))}
                  </dd>
                </div>
              )}
            </dl>
          </section>
          <section aria-labelledby={`${groupId}-schedule`}>
            <h2 id={`${groupId}-schedule`} className="label">
              Schedule
            </h2>
            <dl className="kv">
              <div>
                <dt>Runs</dt>
                <dd>
                  {pipeline.job ? (
                    // A job's step has no schedule of its own: the job starts it, in its order.
                    <>
                      As a step of the job{' '}
                      {can('jobs:view') ? (
                        <Link to={`/jobs/${pipeline.job.id}`} className="link">
                          {pipeline.job.name}
                        </Link>
                      ) : (
                        pipeline.job.name
                      )}
                    </>
                  ) : (
                    scheduleText(pipeline.schedule_type, pipeline.schedule_config, true)
                  )}
                </dd>
              </div>
              {nextRun && (
                <div>
                  <dt>Next run</dt>
                  <dd>
                    {nextRunText(nextRun, now)}
                    <span className="muted">{shortWhen(nextRun.at)}</span>
                  </dd>
                </div>
              )}
              {(pipeline.run_timeout_seconds || options) && (
                <div>
                  <dt>Time limit</dt>
                  <dd>
                    {runTimeoutText(pipeline.run_timeout_seconds, options?.run_timeout_default_seconds ?? 0)}
                  </dd>
                </div>
              )}
              <div>
                <dt>Retries</dt>
                <dd>{retryText(pipeline.max_retries, pipeline.retry_delay_seconds)}</dd>
              </div>
            </dl>
          </section>
        </div>
        {/* Why a column is missing from the destination, and which files are read (#286): both
            were on the edit form alone, which needs pipelines:update. */}
        {copiedColumns && (
          <>
            <p className="muted small" role="note">
              Copies only: {copiedColumns.join(', ')}. Any other column of the source is left out.{' '}
              {/* On request, never as the page opens: it connects to the source. */}
              {sourceUsable && (
                <button
                  type="button"
                  className="link"
                  disabled={compared.busy}
                  onClick={() => void compareWithSource(pipeline, copiedColumns)}
                >
                  {compared.busy ? 'Reading the source…' : 'Compare with the source'}
                </button>
              )}
            </p>
            <p role="status" className={compared.failed ? 'error small' : 'muted small'}>
              {compared.said}
            </p>
          </>
        )}
        {readSchema && readOptions && (
          <p className="muted small" role="note">
            {describeReadOptions(readSchema, readOptions, true)}
          </p>
        )}
        {pipeline.backfill && (
          <p className="muted small" role="status">
            Backfilling: {pipeline.backfill.rows.toLocaleString('en-US')}{' '}
            {pipeline.backfill.rows === 1 ? 'row' : 'rows'} so far
            {pipeline.backfill.since && <>, since {shortWhen(pipeline.backfill.since)}</>}. Each run merges
            its rows and the next starts where it stopped, until a run reaches the end.
          </p>
        )}
        {pipeline.columns_not_in_source.length > 0 && (
          <p className="muted small" role="note">
            No longer in the source: {pipeline.columns_not_in_source.join(', ')}. Kept in the destination,
            empty in new rows.
          </p>
        )}
        {pipeline.columns_not_written.length > 0 && (
          <p className="muted small" role="note">
            No longer written: {pipeline.columns_not_written.join(', ')}. Ferryman's own{' '}
            {pipeline.columns_not_written.length === 1 ? 'column is' : 'columns are'} kept in the destination,
            empty in new rows.
          </p>
        )}
        {pipeline.description && (
          <dl className="kv description">
            <div>
              <dt>Description</dt>
              <dd>{pipeline.description}</dd>
            </div>
          </dl>
        )}
        {stats && (
          <div className="metric-strip totals" aria-label="Totals">
            <RecordTotals stats={stats} />
          </div>
        )}
        {(pipeline.last_run || showTally) && (
          <p className="health">
            {pipeline.last_run && (
              <>
                <span className="muted">Last run</span>{' '}
                <span className={statusClass(pipeline.last_run.status)}>
                  {statusLabel(pipeline.last_run.status)}
                </span>{' '}
                <span className="muted">{relativeTime(pipeline.last_run.queued_at)}</span>
              </>
            )}
            {pipeline.last_run && showTally && <span className="muted"> · </span>}
            {showTally && recent && (
              <span className="muted">
                {recent.filter((r) => FAILURES.has(r.status)).length} of the last{' '}
                {recent.length === 1 ? 'run' : `${recent.length} runs`} failed
              </span>
            )}
          </p>
        )}
      </div>

      {/* One part, three views, each a card whose toolbar starts with the heading that says which is
          shown and ends with the choice of view. The charts hold their place until their runs
          answer, as the skeleton page shows them; nothing is held after a failed load. */}
      {view === 'schema' ? (
        <SchemaHistory
          title={viewTitle}
          tools={viewChoice}
          pipelineId={id ?? ''}
          createdAt={pipeline?.created_at ?? null}
          page={page}
          pageSize={pageSize}
          onPage={(n) => url.set({ page: n })}
          onPageSize={(n) => url.set({ size: n, page: null })}
          // The run alone: a filter left on the run history would come back with "Show all runs".
          onRun={(run) => url.set({ view: null, run, page: null, status: null, from: null, to: null })}
        />
      ) : view === 'charts' ? (
        <div className="list-card">
          <div className="table-filters">
            <div className="list-lead">
              {viewTitle}
              <RefreshButton what="charts" onRefresh={loadCharts} />
            </div>
            <div className="list-actions">{viewChoice}</div>
          </div>
          {chartRuns === null ? (
            !errors.charts && <ChartsSkeleton />
          ) : chartRuns.length > 0 ? (
            <ChartBoundary loading={<ChartsSkeleton />}>
              <RunCharts runs={chartRuns} history={history ?? chartRuns} />
            </ChartBoundary>
          ) : (
            <p className="list-help">No successful run yet: the charts draw successful runs only.</p>
          )}
        </div>
      ) : (
        <div className="list-card">
          <RunFilters
            title={viewTitle}
            tools={viewChoice}
            status={status}
            onStatus={(v) => url.set({ status: v, page: null })}
            from={from}
            onFrom={(v) => url.set({ from: v, page: null })}
            to={to}
            onTo={(v) => url.set({ to: v, page: null })}
            onRefresh={loadRuns}
            onAllRuns={
              oneRun
                ? () => url.set({ run: null, status: null, from: null, to: null, page: null })
                : undefined
            }
          />
          <RunsTable
            runs={runs}
            refreshing={runs !== null && answered !== asking}
            error={errors.runs ?? null}
            openId={oneRun || null}
            onCanceled={canOn('pipelines:operate') ? refresh : undefined}
            onClearFilters={
              status || from || to || oneRun
                ? () => url.set({ status: null, from: null, to: null, run: null, page: null })
                : undefined
            }
          />
          <Pagination
            page={page}
            pageSize={pageSize}
            total={total}
            busy={runs !== null && answered !== asking}
            onPage={(n) => url.set({ page: n })}
            // Back to the first page: a deep page can land past the end of the new paging.
            onPageSize={(n) => url.set({ size: n, page: null })}
          />
        </div>
      )}
    </div>
  )
}
