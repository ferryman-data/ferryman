import { useState } from 'react'
import { api, type Pipeline } from '../api/client'
import { useToast } from '../toast/ToastContext'

interface Props {
  pipeline: Pipeline
  onChanged: () => void
}

// Run is a circled triangle so it stays distinct from the bare triangle used to
// resume a schedule — otherwise a paused pipeline shows two identical glyphs.
const RunIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <circle cx="12" cy="12" r="9" />
    <path d="M10 8.5 16 12l-6 3.5z" fill="currentColor" stroke="none" />
  </svg>
)

const PauseIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M9.5 7.5v9M14.5 7.5v9" />
  </svg>
)

const ResumeIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M8.5 6.5 17.5 12l-9 5.5z" fill="currentColor" stroke="none" />
  </svg>
)

// A circle-with-slash for disable; a power symbol to bring it back.
const DisableIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <circle cx="12" cy="12" r="8.5" />
    <path d="M6 6 18 18" />
  </svg>
)

const EnableIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M12 3.5v8" />
    <path d="M17.5 6.8a8 8 0 1 1-11 0" />
  </svg>
)

export default function PipelineActions({ pipeline, onChanged }: Props) {
  const [busy, setBusy] = useState(false)
  const toast = useToast()
  const paused = pipeline.status === 'PAUSED'
  const disabled = pipeline.status === 'DISABLED'
  const toggleLabel = paused ? 'Resume schedule' : 'Pause schedule'
  // Disabled is a hard stop, so state the rule in the UI rather than letting the
  // user click into the server's 409.
  const blocked = disabled ? 'Pipeline is disabled' : undefined

  // The server is the single guard for "a run is already in progress" — that state is
  // live and would go stale if mirrored into a disabled button here.
  const act = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true)
    try {
      await fn()
      toast.success(`${pipeline.name}: ${done}`)
      onChanged()
    } catch (err) {
      toast.error(`${pipeline.name}: ${err instanceof Error ? err.message : 'Action failed'}`)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="row-actions">
      <button
        type="button"
        className="btn-icon"
        disabled={busy || disabled}
        aria-label="Run now"
        title={blocked ?? 'Run now'}
        onClick={() => void act(() => api.triggerRun(pipeline.id), 'run queued')}
      >
        <RunIcon />
      </button>
      <button
        type="button"
        className="btn-icon"
        disabled={busy || disabled}
        aria-label={toggleLabel}
        title={blocked ?? toggleLabel}
        onClick={() =>
          void act(
            () => (paused ? api.resumePipeline(pipeline.id) : api.pausePipeline(pipeline.id)),
            paused ? 'schedule resumed' : 'schedule paused',
          )
        }
      >
        {paused ? <ResumeIcon /> : <PauseIcon />}
      </button>
      <button
        type="button"
        className="btn-icon"
        disabled={busy}
        aria-label={disabled ? 'Enable pipeline' : 'Disable pipeline'}
        title={disabled ? 'Enable pipeline' : 'Disable pipeline'}
        onClick={() =>
          void act(
            () => (disabled ? api.enablePipeline(pipeline.id) : api.disablePipeline(pipeline.id)),
            disabled ? 'pipeline enabled' : 'pipeline disabled',
          )
        }
      >
        {disabled ? <EnableIcon /> : <DisableIcon />}
      </button>
    </div>
  )
}
