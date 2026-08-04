import { useState } from 'react'
import { api, type Pipeline } from '../api/client'

interface Props {
  pipeline: Pipeline
  onChanged: () => void
}

type Result = { ok: boolean; text: string } | null

export default function PipelineActions({ pipeline, onChanged }: Props) {
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<Result>(null)
  const paused = pipeline.status === 'PAUSED'

  // The server is the single guard for "a run is already in progress" — that state is
  // live and would go stale if mirrored into a disabled button here.
  const act = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true)
    setResult(null)
    try {
      await fn()
      setResult({ ok: true, text: done })
      onChanged()
    } catch (err) {
      setResult({ ok: false, text: err instanceof Error ? err.message : 'Action failed' })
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
        onClick={() => void act(() => api.triggerRun(pipeline.id), 'queued')}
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
      {result && (
        <span className={result.ok ? 'ok test-result' : 'error test-result'}>{result.text}</span>
      )}
    </div>
  )
}
