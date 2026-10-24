import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { api, type Pipeline, type RestartPoint } from '../api/client'
import { useCan } from '../auth/permissions'
import { restartText } from '../lib/restart'
import { shortWhen } from '../lib/runs'
import { useToast } from '../toast/ToastContext'
import ConfirmDialog from './ConfirmDialog'
import Select from './Select'

interface Props {
  pipeline: Pipeline
  onChanged: () => void
}

const RestartIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3" />
    <path d="M4.5 4.5v4h4" />
  </svg>
)

// "Restart from…": where the next run reads from instead of the last checkpoint. The server
// refuses it while a run is in progress, which is live state this page would only mirror stale.
export function RestartButton({ pipeline, onChanged }: Props) {
  const can = useCan()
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
        if (live) setError(e instanceof Error ? e.message : 'Could not load past runs')
      })
    return () => {
      live = false
    }
  }, [open, incremental, pipeline.id])

  const show = () => {
    setFrom('start')
    setPoints(null)
    setRunNow(mayRun)
    setError(null)
    setOpen(true)
  }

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

  const beginning =
    pipeline.read_strategy === 'CDC'
      ? 'Takes a new snapshot of the table, then streams changes.' +
        (pipeline.delete_strategy === 'HARD_DELETE'
          ? ' Rows the source no longer has are deleted from the destination.'
          : '')
      : 'Reads the whole table again.'

  return (
    <>
      <button
        type="button"
        className="btn-icon"
        aria-label={`Restart ${pipeline.name} from…`}
        title="Restart from…"
        onClick={show}
      >
        <RestartIcon />
      </button>
      {/* Portalled: rendered inside .page-head, its Select took the page head's button style. */}
      {open &&
        createPortal(
          <ConfirmDialog
            title={`Restart ${pipeline.name}`}
            body="Choose where the next run starts. Rows already in the destination are matched on the primary key, so nothing is duplicated."
            confirmLabel="Restart"
            danger={false}
            busy={busy}
            error={error}
            canConfirm={from === 'start' || runId !== ''}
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
                    disabled={points !== null && points.length === 0}
                    onChange={() => setFrom('run')}
                  />
                  <span>
                    A past run
                    <span className="muted small">
                      {points !== null && points.length === 0
                        ? 'No successful run has left a watermark to go back to.'
                        : "Reads the rows past that run's watermark again."}
                    </span>
                  </span>
                </label>
              )}
              {incremental && from === 'run' && points && points.length > 0 && (
                <Select
                  ariaLabel="Run to restart from"
                  value={runId}
                  options={points.map((p) => ({
                    value: p.run_id,
                    label: `${shortWhen(p.completed_at)} · ${String(p.cursor_value)}`,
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
          </ConfirmDialog>,
          document.body,
        )}
    </>
  )
}

// While a restart is pending: what the next run will read, and a way to call it off.
export function RestartNotice({ pipeline, onChanged }: Props) {
  const can = useCan()
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  if (!pipeline.restart) return null

  const cancel = async () => {
    setBusy(true)
    try {
      await api.cancelRestart(pipeline.id)
      toast.success(`${pipeline.name}: restart cancelled`)
      onChanged()
    } catch (e) {
      toast.error(`${pipeline.name}: ${e instanceof Error ? e.message : 'Could not cancel the restart'}`)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="restart-note" role="status">
      <span>{restartText(pipeline.restart, pipeline.read_strategy)}</span>
      {can('pipelines:update') && (
        <button type="button" className="btn-ghost" disabled={busy} onClick={() => void cancel()}>
          Cancel restart
        </button>
      )}
    </div>
  )
}
