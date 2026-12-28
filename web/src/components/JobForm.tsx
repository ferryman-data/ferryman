import { useEffect, useId, useRef, useState } from 'react'
import {
  api,
  type CatalogOptions,
  type Connection,
  type ConnectorCatalogEntry,
  type Job,
  type JobStepBody,
  type Pipeline,
} from '../api/client'
import { useCan } from '../auth/permissions'
import { useInvalidFields } from '../lib/invalidFields'
import { loadFailed } from '../lib/errors'
import {
  MAX_JOB_PARAMETERS,
  MAX_JOB_STEPS,
  MAX_SQL_LENGTH,
  PARAMETER_TYPES,
  STEP_KIND_TAG,
  jobProblem,
  namedValues,
  parameterTypeName,
  parameterValue,
  shownValue,
  stepBody,
} from '../lib/jobs'
import { MAX_RETRIES, buildScheduleConfig, timedFromConfig, timedProblem } from '../lib/schedule'
import type { NamedValues } from '../lib/jobs'
import { useToast } from '../toast/ToastContext'
import { CloseIcon, PlusIcon } from './ActionIcons'
import BusyLabel from './BusyLabel'
import ErrorText from './ErrorText'
import FieldHelp from './FieldHelp'
import { ParameterValueInput } from './JobParameterFields'
import JobValuesHelp from './JobValuesHelp'
import ScheduleFields from './ScheduleFields'
import Select from './Select'
import FormSkeleton from './FormSkeleton'
import Tooltip from './Tooltip'

interface Props {
  // Absent: a new job.
  existing?: Job
  onSaved: (job: Job) => void
  onCancel: () => void
}

// A step in the form: what a save sends, a key that stays its own while steps move, and what
// the page shows of it without asking (a stored step's pipeline or connection by name).
interface StepDraft extends JobStepBody {
  key: number
  label?: string | null
  connectionName?: string | null
}

// A parameter in the form: its default as the box holds it, empty for NULL.
interface ParameterDraft {
  key: number
  name: string
  type: string
  text: string
  // The default it was saved with, until its type changes.
  saved?: string | null
}

const MoveIcon = ({ up }: { up: boolean }) => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d={up ? 'M12 18.5v-13M6.5 11 12 5.5 17.5 11' : 'M12 5.5v13M6.5 13 12 18.5 17.5 13'} />
  </svg>
)

export default function JobForm({ existing, onSaved, onCancel }: Props) {
  const can = useCan()
  const toast = useToast()
  // Writing SQL that runs with a connection's sign-in is its own permission; without it the SQL
  // steps a job has can be moved and removed, never written.
  const canSql = can('jobs:sql')
  // A stored step's key is its place when the form opened; a step added since counts on from there.
  const nextKey = useRef(existing?.steps.length ?? 0)
  const [name, setName] = useState(existing?.name ?? '')
  const [description, setDescription] = useState(existing?.description ?? '')
  const [steps, setSteps] = useState<StepDraft[]>(() =>
    (existing?.steps ?? []).map((s, i) => ({
      ...stepBody(s),
      key: i,
      label: s.pipeline_name,
      connectionName: s.connection_name,
    })),
  )
  const nextParameterKey = useRef(existing?.parameters?.length ?? 0)
  const [parameters, setParameters] = useState<ParameterDraft[]>(() =>
    (existing?.parameters ?? []).map((p, i) => ({
      key: i,
      name: p.name,
      type: p.type,
      text: p.default ?? '',
      saved: p.default,
    })),
  )
  const [scheduleType, setScheduleType] = useState(existing?.schedule_type ?? 'MANUAL')
  const cfg = existing?.schedule_config as { interval_seconds?: number } | null | undefined
  const [intervalSeconds, setIntervalSeconds] = useState(cfg?.interval_seconds ?? 3600)
  const [invalidField, reportInvalid] = useInvalidFields()
  const [timed, setTimed] = useState(() =>
    timedFromConfig(existing?.schedule_type === 'TIME_OF_DAY' ? existing.schedule_config : null),
  )
  const [options, setOptions] = useState<CatalogOptions | null>(null)
  const [pipelines, setPipelines] = useState<Pipeline[] | null>(null)
  const [connections, setConnections] = useState<Connection[] | null>(null)
  const [catalog, setCatalog] = useState<ConnectorCatalogEntry[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const id = useId()

  useEffect(() => {
    api
      .catalogOptions()
      .then(setOptions)
      .catch((e) => setLoadError(loadFailed('the schedule options', e)))
    api
      .listPipelines()
      .then(setPipelines)
      .catch((e) => setLoadError(loadFailed('pipelines', e)))
    // The connections a SQL step can run on: only for someone who may write one (jobs:sql
    // implies connections:view, which listing them needs).
    if (canSql) {
      api
        .listConnections()
        .then(setConnections)
        .catch((e) => setLoadError(loadFailed('connections', e)))
      api
        .catalogConnectors()
        .then(setCatalog)
        .catch((e) => setLoadError(loadFailed('the connector catalog', e)))
    }
  }, [canSql])

  if (loadError) return <ErrorText>{loadError}</ErrorText>
  if (!options || !pipelines || (canSql && (!connections || !catalog)))
    return <FormSkeleton className="card form wizard full" fields={6} label="Loading the job's choices…" />

  const change = (key: number, patch: Partial<StepDraft>) =>
    setSteps((current) => current.map((s) => (s.key === key ? { ...s, ...patch } : s)))
  // The first step has none to run beside: one that becomes first stops being joined.
  const firstAlone = (list: StepDraft[]) =>
    list.map((s, i) => (i === 0 && s.with_previous ? { ...s, with_previous: false } : s))
  const move = (index: number, by: -1 | 1) =>
    setSteps((current) => {
      const next = [...current]
      const [step] = next.splice(index, 1)
      next.splice(index + by, 0, step)
      return firstAlone(next)
    })

  // A pipeline a job can start: on a Manual schedule, in no other job, and not in this one twice.
  // The rest stay listed, each saying why it can't be chosen.
  const chosen = new Set(steps.map((s) => s.pipeline_id))
  const pipelineChoices = pipelines
    .filter((p) => !chosen.has(p.id))
    .map((p) => {
      const note =
        p.job && p.job.id !== existing?.id
          ? `in the job ${p.job.name}`
          : p.schedule_type !== 'MANUAL'
            ? 'has a schedule of its own'
            : p.usable === false
              ? 'No access'
              : undefined
      return { value: p.id, label: p.name, disabled: Boolean(note), note }
    })
    .sort((a, b) => Number(a.disabled) - Number(b.disabled) || a.label.localeCompare(b.label))
  // A destination whose connector runs SQL.
  const runsSql = new Set(
    (catalog ?? []).filter((c) => c.role === 'destination' && c.runs_sql).map((c) => c.name),
  )
  const connectionChoices = (connections ?? [])
    .filter((c) => c.roles.includes('destination') && runsSql.has(c.connector))
    .map((c) => {
      const note = !c.usable ? 'No access' : c.status === 'DISABLED' ? 'Disabled' : undefined
      return { value: c.id, label: c.name, disabled: Boolean(note), note }
    })

  const full = steps.length >= MAX_JOB_STEPS
  const scheduleOptions = {
    ...options,
    // Never to an SLA: a job has no one read whose age an SLA could measure.
    schedule_types: options.schedule_types.filter((o) => o.value !== 'SLA_DRIVEN'),
  }
  const changeParameter = (key: number, patch: Partial<ParameterDraft>) =>
    setParameters((current) => current.map((p) => (p.key === key ? { ...p, ...patch } : p)))
  const sentParameters = parameters.map((p) => ({
    name: p.name.trim(),
    type: p.type,
    default: parameterValue(p.text, p.saved),
  }))
  const why =
    jobProblem(name, steps, canSql ? sentParameters : []) ??
    (scheduleType === 'TIME_OF_DAY' ? timedProblem(timed) : null) ??
    invalidField

  const save = async () => {
    setBusy(true)
    setError(null)
    const body = {
      name: name.trim(),
      description: description.trim() || null,
      schedule_type: scheduleType,
      schedule_config: buildScheduleConfig(scheduleType, {
        intervalSeconds,
        slaSeconds: 0,
        minIntervalSeconds: 0,
        timed,
      }),
      steps: steps.map((s) =>
        s.kind === 'PIPELINE'
          ? { kind: s.kind, with_previous: Boolean(s.with_previous), pipeline_id: s.pipeline_id }
          : {
              kind: s.kind,
              with_previous: Boolean(s.with_previous),
              name: s.name?.trim(),
              connection_id: s.connection_id,
              statement: s.statement,
              max_retries: s.max_retries,
              retry_delay_seconds: s.retry_delay_seconds,
            },
      ),
      // Defining a job's parameters is for whoever may write its SQL; from anyone else the list
      // is left out, and the job's stay as they are.
      ...(canSql ? { parameters: sentParameters } : {}),
    }
    try {
      const saved = existing ? await api.updateJob(existing.id, body) : await api.createJob(body)
      toast.success(`${saved.name}: job saved`)
      onSaved(saved)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed')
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
        if (!why && !busy) void save()
      }}
    >
      {error && <ErrorText>{error}</ErrorText>}
      <label>
        <span>
          Name<span aria-hidden="true"> *</span>
        </span>
        <input value={name} onChange={(e) => setName(e.target.value)} maxLength={255} required />
      </label>
      <label>
        Description
        <input value={description} onChange={(e) => setDescription(e.target.value)} maxLength={2000} />
      </label>

      {(canSql || parameters.length > 0) && (
        <>
          <h2 className="form-part">Parameters</h2>
          <p className="muted small">
            Parameters are values your SQL steps can use. Each one has a name, a type and a default, and
            whoever runs the job can change its value for that run.
          </p>
          <p className="muted small">To use one, put its name in double braces in a step's SQL:</p>
          <pre className="err-detail">{'DELETE FROM sales_summary WHERE day = {{ params.day }};'}</pre>
          <p className="muted small">
            The database receives it as a value, not as part of the SQL, so it can't stand for a table or a
            column. Each SQL step lists everything it can use under <strong>Available parameters</strong>.
          </p>
          {canSql ? (
            <>
              <ul className="job-params">
                {parameters.map((p, i) => (
                  <li key={p.key}>
                    <fieldset className="job-param" aria-label={`Parameter ${i + 1}`}>
                      <label>
                        <span>
                          Name<span aria-hidden="true"> *</span>
                        </span>
                        <input
                          className="mono"
                          value={p.name}
                          onChange={(e) => changeParameter(p.key, { name: e.target.value })}
                          maxLength={63}
                          spellCheck={false}
                          autoCapitalize="none"
                          required
                        />
                      </label>
                      <div className="field">
                        <label htmlFor={`${id}-type-${p.key}`}>Type</label>
                        <Select
                          id={`${id}-type-${p.key}`}
                          value={p.type}
                          options={PARAMETER_TYPES}
                          // A default written for one type is rarely one of another. The list reports
                          // a pick of the type it already shows too, which changes nothing.
                          onChange={(type) => {
                            if (type !== p.type) changeParameter(p.key, { type, text: '', saved: undefined })
                          }}
                        />
                      </div>
                      <div className="field">
                        {p.type === 'BOOLEAN' ? (
                          <span className="field-name">Default</span>
                        ) : (
                          <label htmlFor={`${id}-default-${p.key}`}>Default</label>
                        )}
                        <ParameterValueInput
                          id={`${id}-default-${p.key}`}
                          type={p.type}
                          value={p.text}
                          onChange={(text) => changeParameter(p.key, { text })}
                          label={`Default of parameter ${i + 1}`}
                          describedBy={`${id}-parameters-help`}
                        />
                      </div>
                    </fieldset>
                    <Tooltip text="Remove parameter">
                      <button
                        type="button"
                        className="btn-icon danger"
                        aria-label={`Remove parameter ${p.name.trim() || i + 1}`}
                        onClick={() => setParameters((current) => current.filter((x) => x.key !== p.key))}
                      >
                        <CloseIcon />
                      </button>
                    </Tooltip>
                  </li>
                ))}
              </ul>
              {parameters.length < MAX_JOB_PARAMETERS && (
                <div className="job-step-add">
                  <button
                    type="button"
                    className="btn-ghost"
                    onClick={() =>
                      setParameters((current) => [
                        ...current,
                        { key: nextParameterKey.current++, name: '', type: 'TEXT', text: '' },
                      ])
                    }
                  >
                    <PlusIcon />
                    Add parameter
                  </button>
                </div>
              )}
              <FieldHelp
                id={`${id}-parameters-help`}
                text={
                  parameters.length >= MAX_JOB_PARAMETERS
                    ? `A job holds up to ${MAX_JOB_PARAMETERS} parameters. Leave a default empty for NULL.`
                    : 'Leave a default empty for NULL. A date and time needs its time zone, like 2026-01-31T08:00:00Z.'
                }
              />
            </>
          ) : (
            <>
              <dl className="kv">
                {parameters.map((p) => (
                  <div key={p.key}>
                    <dt className="mono">{p.name}</dt>
                    <dd>
                      {parameterTypeName(p.type)}, default{' '}
                      <span className="mono">{shownValue(parameterValue(p.text, p.saved))}</span>
                    </dd>
                  </div>
                ))}
              </dl>
              <p className="muted small">Changing a job's parameters needs the permission jobs:sql.</p>
            </>
          )}
        </>
      )}

      <h2 className="form-part">Steps</h2>
      <p className="muted small">
        They run from the top. A step starts when the one before it has succeeded, or together with it when it
        is set to run beside it. When one fails, or is canceled, the steps running beside it finish and the
        job stops there. A pipeline keeps its own retries.
      </p>
      <ol className="job-steps editing">
        {steps.map((s, i) => (
          <li key={s.key}>
            <span className="job-step-n mono" aria-hidden="true">
              {i + 1}
            </span>
            <div className="job-step-body">
              {s.kind === 'PIPELINE' ? (
                <div className="job-step-head">
                  <span className={STEP_KIND_TAG.PIPELINE}>Pipeline</span>
                  <span>{pipelines.find((p) => p.id === s.pipeline_id)?.name ?? s.label}</span>
                </div>
              ) : (
                <SqlStepFields
                  n={i + 1}
                  step={s}
                  editable={canSql}
                  connections={connectionChoices}
                  values={namedValues(
                    steps.map((x) => ({
                      kind: x.kind,
                      name:
                        (x.kind === 'PIPELINE'
                          ? (pipelines.find((p) => p.id === x.pipeline_id)?.name ?? x.label)
                          : x.name?.trim()) ?? '',
                      with_previous: x.with_previous,
                    })),
                    i,
                    sentParameters,
                  )}
                  onChange={(patch) => change(s.key, patch)}
                />
              )}
              {i > 0 && (
                <label className="toggle-field">
                  Run beside step {i}, starting together with it
                  <span className="switch">
                    <input
                      type="checkbox"
                      role="switch"
                      aria-label={`Run step ${i + 1} beside step ${i}`}
                      checked={Boolean(s.with_previous)}
                      onChange={(e) => change(s.key, { with_previous: e.target.checked })}
                    />
                    <span className="track" aria-hidden>
                      <span className="knob" />
                    </span>
                  </span>
                </label>
              )}
            </div>
            <div className="row-actions">
              <Tooltip text="Move up" reason={i === 0 ? 'It is the first step' : undefined}>
                <button
                  type="button"
                  className="btn-icon"
                  aria-label={`Move step ${i + 1} up`}
                  onClick={() => i > 0 && move(i, -1)}
                >
                  <MoveIcon up />
                </button>
              </Tooltip>
              <Tooltip text="Move down" reason={i === steps.length - 1 ? 'It is the last step' : undefined}>
                <button
                  type="button"
                  className="btn-icon"
                  aria-label={`Move step ${i + 1} down`}
                  onClick={() => i < steps.length - 1 && move(i, 1)}
                >
                  <MoveIcon up={false} />
                </button>
              </Tooltip>
              <Tooltip text="Remove step">
                <button
                  type="button"
                  className="btn-icon danger"
                  aria-label={`Remove step ${i + 1}`}
                  onClick={() => setSteps((current) => firstAlone(current.filter((x) => x.key !== s.key)))}
                >
                  <CloseIcon />
                </button>
              </Tooltip>
            </div>
          </li>
        ))}
      </ol>
      {steps.length === 0 && <p className="muted small">No steps yet.</p>}
      {!full && (
        <div className="job-step-add">
          <Select
            ariaLabel="Add a pipeline as a step"
            value=""
            placeholder="Add a pipeline…"
            options={pipelineChoices}
            describedBy={`${id}-add-help`}
            onChange={(pipelineId) =>
              setSteps((current) => [
                ...current,
                { kind: 'PIPELINE', pipeline_id: pipelineId, key: nextKey.current++ },
              ])
            }
          />
          {canSql && (
            <button
              type="button"
              className="btn-ghost"
              onClick={() =>
                setSteps((current) => [
                  ...current,
                  {
                    kind: 'SQL',
                    name: '',
                    connection_id:
                      connectionChoices.filter((c) => !c.disabled).length === 1
                        ? connectionChoices.find((c) => !c.disabled)?.value
                        : '',
                    statement: '',
                    max_retries: 0,
                    retry_delay_seconds: 60,
                    key: nextKey.current++,
                  },
                ])
              }
            >
              <PlusIcon />
              Add SQL step
            </button>
          )}
        </div>
      )}
      <FieldHelp
        id={`${id}-add-help`}
        text={
          full
            ? `A job holds up to ${MAX_JOB_STEPS} steps.`
            : `A pipeline can be a step when its schedule is Manual and it is in no other job: the job is what starts it.${
                canSql ? '' : ' Adding or changing a SQL step needs the permission jobs:sql.'
              }`
        }
      />

      <h2 className="form-part">Schedule</h2>
      <ScheduleFields
        options={scheduleOptions}
        scheduleType={scheduleType}
        intervalSeconds={intervalSeconds}
        slaSeconds={0}
        minIntervalSeconds={0}
        timed={timed}
        onScheduleType={setScheduleType}
        onInterval={setIntervalSeconds}
        onSla={() => {}}
        onMinInterval={() => {}}
        onTimed={setTimed}
        onInvalid={reportInvalid}
      />

      <div className="form-foot">
        <div className="actions">
          <button
            type="submit"
            disabled={busy || Boolean(why)}
            aria-describedby={why ? `${id}-why` : undefined}
          >
            <BusyLabel busy={busy} doing="Saving…">
              {existing ? 'Save changes' : 'Create job'}
            </BusyLabel>
          </button>
          <button type="button" className="link" onClick={onCancel}>
            Cancel
          </button>
        </div>
        {why && (
          <p id={`${id}-why`} className="muted small wizard-why">
            {why}
          </p>
        )}
      </div>
    </form>
  )
}

function SqlStepFields({
  n,
  step,
  editable,
  connections,
  values,
  onChange,
}: {
  n: number
  step: StepDraft
  editable: boolean
  connections: { value: string; label: string; disabled?: boolean; note?: string }[]
  values: NamedValues[]
  onChange: (patch: Partial<StepDraft>) => void
}) {
  const id = useId()
  const [retries, setRetries] = useState(String(step.max_retries ?? 0))
  const fits = (value: string) => {
    const number = Number(value)
    return value !== '' && Number.isInteger(number) && number >= 0 && number <= MAX_RETRIES
  }
  const [invalid, setInvalid] = useState(false)
  return (
    <>
      <div className="job-step-head">
        <span className={STEP_KIND_TAG.SQL}>SQL</span>
        {!editable && (
          <span className="muted small">
            {step.name} on {step.connectionName}
          </span>
        )}
      </div>
      <fieldset className="job-step-fields" disabled={!editable} aria-label={`Step ${n}: SQL`}>
        <label>
          <span>
            Name<span aria-hidden="true"> *</span>
          </span>
          <input
            value={step.name ?? ''}
            onChange={(e) => onChange({ name: e.target.value })}
            maxLength={255}
            required
          />
        </label>
        <div className="field">
          <label htmlFor={`${id}-connection`}>
            <span>
              Runs on<span aria-hidden="true"> *</span>
            </span>
          </label>
          {editable ? (
            <Select
              id={`${id}-connection`}
              value={step.connection_id ?? ''}
              placeholder="Choose a destination connection"
              options={connections}
              onChange={(connectionId) => onChange({ connection_id: connectionId })}
              describedBy={`${id}-connection-help`}
              required
            />
          ) : (
            <input id={`${id}-connection`} value={step.connectionName ?? ''} readOnly />
          )}
          <FieldHelp
            id={`${id}-connection-help`}
            text="A PostgreSQL, SQL Server or Snowflake destination. The SQL runs with this connection's own sign-in, and may do whatever that sign-in may."
          />
        </div>
        <div className="field wide">
          <label htmlFor={`${id}-sql`}>
            <span>
              SQL<span aria-hidden="true"> *</span>
            </span>
          </label>
          <textarea
            id={`${id}-sql`}
            className="key-text"
            value={step.statement ?? ''}
            onChange={(e) => onChange({ statement: e.target.value })}
            maxLength={MAX_SQL_LENGTH}
            spellCheck={false}
            aria-describedby={`${id}-sql-help`}
            required
          />
          <FieldHelp
            id={`${id}-sql-help`}
            text="One statement or several, ended with semicolons. They run in one transaction where the database allows it, and the text is kept in the audit log."
          />
          <div className="job-step-add">
            <JobValuesHelp n={n} groups={values} />
          </div>
        </div>
        <div className="field">
          <label htmlFor={`${id}-retries`}>Retries after a failure</label>
          <input
            id={`${id}-retries`}
            className="short"
            type="number"
            inputMode="numeric"
            min={0}
            max={MAX_RETRIES}
            step={1}
            value={retries}
            aria-describedby={invalid ? `${id}-retries-help ${id}-retries-error` : `${id}-retries-help`}
            aria-invalid={invalid || undefined}
            onChange={(e) => {
              setRetries(e.target.value)
              // One that doesn't fit is kept as not a number, which jobProblem refuses: the
              // step never keeps the value the box no longer shows.
              if (fits(e.target.value)) setInvalid(false)
              onChange({ max_retries: fits(e.target.value) ? Number(e.target.value) : Number.NaN })
            }}
            onBlur={() => setInvalid(!fits(retries))}
          />
          <FieldHelp
            id={`${id}-retries-help`}
            text="0 never runs it twice. Give it retries only when running this SQL again after a failure part way is safe."
          />
          {invalid && (
            <p id={`${id}-retries-error`} className="error small">
              A whole number from 0 to {MAX_RETRIES}.
            </p>
          )}
        </div>
      </fieldset>
    </>
  )
}
