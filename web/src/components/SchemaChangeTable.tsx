import type { ReactNode } from 'react'
import type { SchemaChangeEvent } from '../api/client'
import { changedWhen } from '../lib/schemaChanges'
import SchemaChangeLine from './SchemaChangeLine'
import { SkeletonRows } from './Skeleton'
import TableScroll from './TableScroll'

// The rows of a schema history, newest first, a row a run: a pipeline's page pages through them
// (SchemaHistory), the Catalog shows a table's latest. A change outlives the run that made it:
// once that run is deleted, the row says so in place of the way to it.
export default function SchemaChangeTable({
  events,
  loading,
  busy,
  createdAt,
  run,
}: {
  events: SchemaChangeEvent[] | null
  // Asked and not yet answered for the first time.
  loading: boolean
  busy?: boolean
  // When the pipeline was created, where the rows shown reach back to it: the history's last row.
  createdAt: string | null
  // The way to the run that made a change, as the page showing it gets there.
  run: (runId: string) => ReactNode
}) {
  return (
    <TableScroll>
      <table className="grid" aria-busy={busy || undefined}>
        <thead>
          <tr>
            <th>When</th>
            <th className="grow">Changes</th>
            <th>Run</th>
          </tr>
        </thead>
        <tbody>
          {(events ?? []).map((e) => (
            <tr key={e.id}>
              <td className="when">{changedWhen(e.changed_at)}</td>
              <td className="grow reason" data-label="Changes">
                <ul className="schema-changes">
                  {e.changes.map((c) => (
                    <li key={`${c.column}-${c.change}`}>
                      <SchemaChangeLine change={c} />
                    </li>
                  ))}
                </ul>
              </td>
              <td data-label="Run">
                {e.run_id ? run(e.run_id) : <span className="muted">No longer kept</span>}
              </td>
            </tr>
          ))}
          {createdAt && (
            <tr>
              <td className="when">{changedWhen(createdAt)}</td>
              <td className="grow reason" data-label="Changes">
                Pipeline created
              </td>
              <td className="muted" data-label="Run">
                —
              </td>
            </tr>
          )}
          {loading && <SkeletonRows />}
        </tbody>
      </table>
    </TableScroll>
  )
}
