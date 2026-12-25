import { useEffect, useState } from 'react'
import { api, type Pipeline, type RestartPoint } from '../api/client'
import { useCanOn } from '../auth/permissions'
import { fromBeginningText, restartText, watermarkLabel } from '../lib/restart'
import { useToast } from '../toast/ToastContext'
import { RestartIcon } from './ActionIcons'
import ConfirmDialog from './ConfirmDialog'
import ErrorText from './ErrorText'
import Notice from './Notice'
import Select from './Select'
import Tooltip from './Tooltip'

interface Props {
  pipeline: Pipeline
  onChanged: () => void
}

// "Restart from…": where the next run reads from instead of the last checkpoint. The server
// refuses it while a run is in progress, which is live state this page would only mirror stale.
export function RestartButton({ pipeline, onChanged }: Props) {
  const can = useCanOn(pipeline)
  const toast = useToast()
  const incremental = pipeline.read_strategy === 'INCREMENTAL'
  const mayRun = can('pipelines:operate') && pipeline.status !== 'DISABLED'
  const [open, setOpen] = useState(false)
  const [from, setFrom] = useState<'start' | 'run'>('start')
  const [points, setPoints] = useState<RestartPoint[] | null>(null)
  const [runId, setRunId] = useState('')
  const [runNow, setRunNow] = useState(mayRun)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // The past watermarks' own error: shown under their choice, and never mistaken for the restart's.
  const [pointsError, setPointsError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    if (!open || !incremental) return
    let live = true
    api
      .restartPoints(pipeline.id)
      .then((p) => {
        if (!live) return
        setPoints(p)
        setRunId(p[0]?.run_id ?? '')
      })
      .catch((e) => {
        if (live) setPointsError(e instanceof Error ? e.message : 'Could not load past watermarks')
      })
    return () => {
      live = false
    }
  }, [open, incremental, pipeline.id, attempt])

  const show = () => {
    setFrom('start')
    setPoints(null)
    // With the list: kept from the last time the dialog was open, it enabled Restart for a
    // run that was nowhere on screen, before this opening's list had arrived or when it failed.
    setRunId('')
    setRunNow(mayRun)
    setError(null)
    setPointsError(null)
    setOpen(true)
  }

  const retryPoints = () => {
    setPointsError(null)
    setAttempt((n) => n + 1)
  }

  // A past watermark can be chosen only from a list that is on screen.
  const noPastRun = points === null || points.length === 0

  const confirm = async () => {
    setBusy(true)
    setError(null)
    try {
      await api.setRestart(pipeline.id, from === 'start' ? { from } : { from, run_id: runId })
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not set the restart')
      setBusy(false)
      return
    }
    setOpen(false)
    setBusy(false)
    if (runNow) {
      try {
        await api.triggerRun(pipeline.id)
        toast.success(`${pipeline.name}: restart set, run queued`)
      } catch (e) {
        // The restart stands; only the run didn't start, and the next one will use it.
        toast.error(
          `${pipeline.name}: restart set, but the run didn't start: ${e instanceof Error ? e.message : e}`,
        )
      }
    } else toast.success(`${pipeline.name}: restart set for the next run`)
    onChanged()
  }

  const beginning = fromBeginningText(pipeline.read_strategy, pipeline.delete_strategy)

  return (
    <>
      <Tooltip text="Restart from…">
        <button
          type="button"
          className="btn-icon act-restart"
          aria-label={`Restart ${pipeline.name} from…`}
          onClick={show}
        >
          <RestartIcon />
        </button>
      </Tooltip>
      {open && (
        <ConfirmDialog
          title={`Restart ${pipeline.name}`}
          body="Choose where the next run starts. Rows already in the destination are matched on the primary key, so nothing is duplicated."
          confirmLabel="Restart"
          danger={false}
          busy={busy}
          error={error}
          canConfirm={from === 'start' || (!noPastRun && runId !== '')}
          why="Choose a watermark to restart from."
          onConfirm={() => void confirm()}
          onCancel={() => setOpen(false)}
        >
          <fieldset className="modal-field restart-choices">
            <legend>
              <span className="field-name">Start from</span>
            </legend>
            <label className="radio-block">
              <input
                type="radio"
                name="restart-from"
                checked={from === 'start'}
                onChange={() => setFrom('start')}
              />
              <span>
                The beginning
                <span className="muted small">{beginning}</span>
              </span>
            </label>
            {incremental && (
              <label className="radio-block">
                <input
                  type="radio"
                  name="restart-from"
                  checked={from === 'run'}
                  disabled={noPastRun}
                  onChange={() => setFrom('run')}
                />
                <span>
                  A past watermark
                  <span className="muted small">
                    {points === null
                      ? pointsError
                        ? 'The past watermarks could not be loaded.'
                        : 'Loading past watermarks…'
                      : points.length === 0
                        ? 'No successful run has left a watermark to go back to.'
                        : 'Reads the rows past that watermark again.'}
                  </span>
                </span>
              </label>
            )}
            {incremental && pointsError && (
              <ErrorText>
                {pointsError}{' '}
                <button type="button" className="link" onClick={retryPoints}>
                  Try again
                </button>
              </ErrorText>
            )}
            {incremental && from === 'run' && points && points.length > 0 && (
              <Select
                ariaLabel="Watermark to restart from"
                value={runId}
                options={points.map((p) => ({
                  value: p.run_id,
                  // The watermark as stored, and nothing else: it is what the next run reads past.
                  label: watermarkLabel(p.cursor_text),
                }))}
                onChange={setRunId}
              />
            )}
          </fieldset>
          {mayRun && (
            <label className="toggle-field modal-field">
              Run now
              <span className="switch">
                <input
                  type="checkbox"
                  role="switch"
                  aria-label="Run now"
                  checked={runNow}
                  onChange={(e) => setRunNow(e.target.checked)}
                />
                <span className="track" aria-hidden>
                  <span className="knob" />
                </span>
              </span>
            </label>
          )}
        </ConfirmDialog>
      )}
    </>
  )
}

// While a restart is pending: what the next run will read, and a way to call it off.
export function RestartNotice({ pipeline, onChanged }: Props) {
  const can = useCanOn(pipeline)
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  if (!pipeline.restart) return null

  const cancel = async () => {
    setBusy(true)
    try {
      await api.cancelRestart(pipeline.id)
      toast.success(`${pipeline.name}: restart canceled`)
      onChanged()
    } catch (e) {
      toast.error(`${pipeline.name}: ${e instanceof Error ? e.message : 'Could not cancel the restart'}`)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Notice
      tone="info"
      role="status"
      title={restartText(pipeline.restart, pipeline.read_strategy)}
      action={
        // One the server set stays: the checkpoint it replaces describes a place, or a table, that is gone.
        can('pipelines:update') &&
        !pipeline.restart.because && (
          <button type="button" className="btn-ghost" disabled={busy} onClick={() => void cancel()}>
            Cancel restart
          </button>
        )
      }
    />
  )
}
