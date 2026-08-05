import { useState } from 'react'
import { api, type Pipeline } from '../api/client'
import { useToast } from '../toast/ToastContext'

interface Props {
  pipeline: Pipeline
  onChanged: () => void
}

export default function PipelineActions({ pipeline, onChanged }: Props) {
  const [busy, setBusy] = useState(false)
  const toast = useToast()
  const paused = pipeline.status === 'PAUSED'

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
        className="btn-ghost"
        disabled={busy}
        onClick={() => void act(() => api.triggerRun(pipeline.id), 'run queued')}
      >
        Run now
      </button>
      <button
        type="button"
        className="btn-ghost"
        disabled={busy}
        onClick={() =>
          void act(
            () => (paused ? api.resumePipeline(pipeline.id) : api.pausePipeline(pipeline.id)),
            paused ? 'schedule resumed' : 'schedule paused',
          )
        }
      >
        {paused ? 'Resume schedule' : 'Pause schedule'}
      </button>
    </div>
  )
}
