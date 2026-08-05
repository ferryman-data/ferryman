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

export default function PipelineActions({ pipeline, onChanged }: Props) {
  const [busy, setBusy] = useState(false)
  const toast = useToast()
  const paused = pipeline.status === 'PAUSED'
  const toggleLabel = paused ? 'Resume schedule' : 'Pause schedule'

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
        disabled={busy}
        aria-label="Run now"
        title="Run now"
        onClick={() => void act(() => api.triggerRun(pipeline.id), 'run queued')}
      >
        <RunIcon />
      </button>
      <button
        type="button"
        className="btn-icon"
        disabled={busy}
        aria-label={toggleLabel}
        title={toggleLabel}
        onClick={() =>
          void act(
            () => (paused ? api.resumePipeline(pipeline.id) : api.pausePipeline(pipeline.id)),
            paused ? 'schedule resumed' : 'schedule paused',
          )
        }
      >
        {paused ? <ResumeIcon /> : <PauseIcon />}
      </button>
    </div>
  )
}
