import { useId, useState, type ReactNode } from 'react'
import { api, type Job } from '../api/client'
import { useCanOn } from '../auth/permissions'
import { givenValues, startSteps, valueProblem } from '../lib/jobs'
import { useToast } from '../toast/ToastContext'
import { PauseIcon, ResumeIcon, RunIcon } from './ActionIcons'
import ConfirmDialog from './ConfirmDialog'
import DeleteButton from './DeleteButton'
import FieldHelp from './FieldHelp'
import JobRunValues from './JobParameterFields'
import Select from './Select'
import Tooltip from './Tooltip'

interface Props {
  job: Job
  onChanged: () => void
  onDeleted?: () => void
  // On the job's own page: Run now is a named primary button at the end, after `children` (the
  // page's Edit), as on a pipeline's page. In a row every action stays an icon.
  labeled?: boolean
  children?: ReactNode
}

export default function JobActions({ job, onChanged, onDeleted, labeled, children }: Props) {
  const [busy, setBusy] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [modalError, setModalError] = useState<string | null>(null)
  const toast = useToast()
  const can = useCanOn(job)
  const canOperate = can('jobs:operate')
  const paused = job.status === 'PAUSED'
  const toggleLabel = paused ? 'Resume schedule' : 'Pause schedule'
  // A run, by hand too, needs every connection its steps act through active, as a pipeline's
  // (#484). Its own schedule is still its own to pause or resume.
  const held = job.held_by
  const runBlocked = held
    ? `${held.connection_name} is ${held.state.toLowerCase()}: nothing runs through it`
    : undefined

  // "A run is already in progress" is the server's to say: mirrored into a disabled button here,
  // it would go stale.
  const act = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true)
    try {
      await fn()
      toast.success(`${job.name}: ${done}`)
      onChanged()
    } catch (err) {
      toast.error(`${job.name}: ${err instanceof Error ? err.message : 'Action failed'}`)
    } finally {
      setBusy(false)
    }
  }
  // A job with parameters asks for this run's values first; one without starts at once.
  const parameters = job.parameters ?? []
  const [texts, setTexts] = useState<Record<string, string>>({})
  const [asking, setAsking] = useState(false)
  const defaults = () => Object.fromEntries(parameters.map((p) => [p.name, p.default ?? '']))
  const valuesWhy =
    parameters.map((p) => valueProblem(p.name, texts[p.name] ?? '')).find((problem) => problem) ?? null
  const run = () => {
    if (parameters.length === 0) return void act(() => api.triggerJobRun(job.id), 'run started')
    setModalError(null)
    setTexts(defaults())
    setAsking(true)
  }
  const runWithValues = async () => {
    setBusy(true)
    setModalError(null)
    try {
      await api.triggerJobRun(job.id, undefined, givenValues(parameters, texts))
      toast.success(`${job.name}: run started`)
      setAsking(false)
      onChanged()
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Run failed')
    } finally {
      setBusy(false)
    }
  }

  // Run from a step: only on the job's page, and only for a job with a later step to start at.
  const starts = startSteps(job.steps)
  const [choosing, setChoosing] = useState(false)
  const [from, setFrom] = useState('')
  const fromId = useId()
  const runFrom = async () => {
    setBusy(true)
    setModalError(null)
    try {
      await api.triggerJobRun(job.id, Number(from), givenValues(parameters, texts))
      toast.success(`${job.name}: run started from step ${from}`)
      setChoosing(false)
      onChanged()
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Run failed')
    } finally {
      setBusy(false)
    }
  }

  const confirmDelete = async () => {
    setBusy(true)
    setModalError(null)
    try {
      await api.deleteJob(job.id)
      toast.success(`${job.name}: deleted`)
      setConfirming(false)
      ;(onDeleted ?? onChanged)()
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Delete failed')
    } finally {
      setBusy(false)
    }
  }

  const runFromStep = (
    <button
      type="button"
      className="btn-secondary"
      disabled={busy}
      onClick={() => {
        setModalError(null)
        setFrom(String(starts[1]?.step))
        setTexts(defaults())
        setChoosing(true)
      }}
    >
      Run from step…
    </button>
  )
  const runNow = (
    <button type="button" className="btn" disabled={busy} onClick={run}>
      <RunIcon />
      Run now
    </button>
  )

  return (
    <>
      <div className="row-actions">
        {canOperate && (
          <>
            {!labeled && (
              <Tooltip text="Run now" reason={runBlocked}>
                <button
                  type="button"
                  className="btn-icon act-run"
                  disabled={busy}
                  aria-label={`Run ${job.name} now`}
                  onClick={run}
                >
                  <RunIcon />
                </button>
              </Tooltip>
            )}
            <Tooltip text={toggleLabel}>
              <button
                type="button"
                className={paused ? 'btn-icon act-resume' : 'btn-icon act-pause'}
                disabled={busy}
                aria-label={`${toggleLabel} for ${job.name}`}
                onClick={() =>
                  void act(
                    () => (paused ? api.resumeJob(job.id) : api.pauseJob(job.id)),
                    paused ? 'schedule resumed' : 'schedule paused',
                  )
                }
              >
                {paused ? <ResumeIcon /> : <PauseIcon />}
              </button>
            </Tooltip>
          </>
        )}
        {can('jobs:delete') && (
          <DeleteButton
            label={`Delete ${job.name}`}
            title="Delete job"
            disabled={busy}
            onClick={() => {
              setModalError(null)
              setConfirming(true)
            }}
          />
        )}
        {labeled && children}
        {labeled &&
          canOperate &&
          starts.length > 1 &&
          (runBlocked ? (
            <Tooltip text="Run from step" reason={runBlocked}>
              {runFromStep}
            </Tooltip>
          ) : (
            runFromStep
          ))}
        {labeled &&
          canOperate &&
          // Its name is on it, so it takes a tooltip only to say why it can't run.
          (runBlocked ? (
            <Tooltip text="Run now" reason={runBlocked}>
              {runNow}
            </Tooltip>
          ) : (
            runNow
          ))}
      </div>
      {choosing && (
        <ConfirmDialog
          title="Run from a step"
          confirmLabel="Run from this step"
          danger={false}
          asForm
          error={modalError}
          busy={busy}
          canConfirm={!valuesWhy}
          why={valuesWhy}
          onConfirm={() => void runFrom()}
          onCancel={() => setChoosing(false)}
        >
          <label className="modal-typed">
            <span>Start at</span>
            <Select
              ariaLabel="Start at"
              value={from}
              options={starts.map((s) => ({ value: String(s.step), label: s.label }))}
              onChange={setFrom}
              describedBy={`${fromId}-help`}
            />
          </label>
          <FieldHelp
            id={`${fromId}-help`}
            text="The steps before it are left out of this run: nothing is loaded again for them. Steps that run side by side start together, so a run starts at the first of them."
          />
          {parameters.length > 0 && (
            <JobRunValues
              parameters={parameters}
              texts={texts}
              onChange={(name, text) => setTexts((current) => ({ ...current, [name]: text }))}
            />
          )}
        </ConfirmDialog>
      )}
      {asking && (
        <ConfirmDialog
          title={`Run ${job.name}`}
          confirmLabel="Run now"
          danger={false}
          asForm
          error={modalError}
          busy={busy}
          canConfirm={!valuesWhy}
          why={valuesWhy}
          onConfirm={() => void runWithValues()}
          onCancel={() => setAsking(false)}
        >
          <JobRunValues
            parameters={parameters}
            texts={texts}
            onChange={(name, text) => setTexts((current) => ({ ...current, [name]: text }))}
          />
        </ConfirmDialog>
      )}
      {confirming && (
        <ConfirmDialog
          title="Delete job"
          body={
            <>
              <strong>{job.name}</strong> and the history of its runs will be removed. Its pipelines stay,
              with their own runs, and no table is touched. This cannot be undone.
            </>
          }
          confirmLabel="Delete job"
          error={modalError}
          busy={busy}
          onConfirm={() => void confirmDelete()}
          onCancel={() => setConfirming(false)}
        />
      )}
    </>
  )
}
