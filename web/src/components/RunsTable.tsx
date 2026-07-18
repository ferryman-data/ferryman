import { useState } from 'react'
import type { Run } from '../api/client'
import { formatDuration, isRetryable, statusClass, statusLabel } from '../lib/runs'

interface Props {
  runs: Run[]
  pipelineName?: (id: string) => string
}

function when(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString() : '—'
}

export default function RunsTable({ runs, pipelineName }: Props) {
  const [open, setOpen] = useState<string | null>(null)

  return (
    <table className="grid">
      <thead>
        <tr>
          {pipelineName && <th>Pipeline</th>}
          <th>Status</th>
          <th>Started</th>
          <th>Duration</th>
          <th className="num">Extract</th>
          <th className="num">Write</th>
          <th className="num">Skip</th>
        </tr>
      </thead>
      <tbody>
        {runs.map((r) => {
          const expandable = Boolean(r.error_message)
          const isOpen = open === r.id
          return (
            <RunRows
              key={r.id}
              run={r}
              pipelineName={pipelineName}
              expandable={expandable}
              isOpen={isOpen}
              onToggle={() => setOpen(isOpen ? null : r.id)}
              when={when}
            />
          )
        })}
        {runs.length === 0 && (
          <tr>
            <td colSpan={pipelineName ? 7 : 6} className="muted">
              No runs yet.
            </td>
          </tr>
        )}
      </tbody>
    </table>
  )
}

function RunRows({
  run: r,
  pipelineName,
  expandable,
  isOpen,
  onToggle,
  when,
}: {
  run: Run
  pipelineName?: (id: string) => string
  expandable: boolean
  isOpen: boolean
  onToggle: () => void
  when: (iso: string | null) => string
}) {
  const cols = pipelineName ? 7 : 6
  return (
    <>
      <tr className={expandable ? 'clickable' : ''} onClick={expandable ? onToggle : undefined}>
        {pipelineName && <td className="mono">{pipelineName(r.pipeline_id)}</td>}
        <td>
          <span className={statusClass(r.status)}>{statusLabel(r.status)}</span>
          {isRetryable(r.status) && <span className="muted small"> · retry {r.attempt}</span>}
        </td>
        <td>{when(r.started_at ?? r.queued_at)}</td>
        <td>{formatDuration(r)}</td>
        <td className="num">{r.records_extracted || '—'}</td>
        <td className="num">{r.records_written || '—'}</td>
        <td className="num">{r.records_skipped || '—'}</td>
      </tr>
      {isOpen && r.error_message && (
        <tr>
          <td colSpan={cols}>
            <pre className="err-detail">{r.error_message}</pre>
          </td>
        </tr>
      )}
    </>
  )
}
