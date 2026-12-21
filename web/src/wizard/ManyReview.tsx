import { Link } from 'react-router-dom'
import type { DataLoss, PipelineCreate } from '../api/client'
import ListFoot from '../components/ListFoot'
import { FullText } from '../components/Tooltip'
import TableScroll from '../components/TableScroll'

// One ticked table on the review: what it gets, and where it stands.
export interface ReviewRow {
  table: string
  // The pipeline it gets and where that writes; absent for a table left out.
  name?: string
  writesTo?: string | null
  state: 'checking' | 'ready' | 'out' | 'creating' | 'created' | 'failed'
  // Why it was left out, or why its create failed.
  reason?: string
  // Its columns couldn't be read: the row offers to read them again.
  retry?: boolean
  // The pipeline made for it.
  pipelineId?: string
  // Its create failed with no word from the API that it was refused (the answer was lost, or the
  // server failed): the pipeline may exist all the same.
  unsure?: boolean
  // The create that failed, as it was sent: what a pipeline found afterwards is held against.
  sent?: PipelineCreate
  // What pre-flight is asked about, and what it said the destination would lose.
  spec?: Record<string, unknown>
  losses?: DataLoss[]
  // Pre-flight couldn't run for it: the server checks on create.
  unchecked?: boolean
}

function resultText(row: ReviewRow): string {
  switch (row.state) {
    case 'checking':
      return 'Checking…'
    case 'ready':
      return 'Ready'
    case 'out':
      return `Left out: ${row.reason}`
    case 'creating':
      return 'Creating…'
    case 'created':
      return 'Created'
    case 'failed':
      return `Failed: ${row.reason}`
  }
}

const TONE: Record<ReviewRow['state'], string> = {
  checking: 'muted',
  ready: '',
  out: 'muted',
  creating: 'muted',
  created: '',
  failed: 'error',
}

// The review's list: every ticked table, the pipeline it gets, where that writes, and its result
// before and after Create. It makes no requests.
export default function ManyReview({
  rows,
  onRetrySchema,
}: {
  rows: ReviewRow[]
  onRetrySchema: (table: string) => void
}) {
  return (
    <div className="list-card">
      <TableScroll>
        <table className="grid">
          <thead>
            <tr>
              <th>Table</th>
              <th className="grow">Pipeline</th>
              <th>Writes to</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.table}>
                <td className="mono">{row.table}</td>
                {/* Cut at the column's width, with the whole name on hover, as every list's name is. */}
                <FullText text={row.name ?? ''}>
                  <td className="grow" data-label="Pipeline">
                    {row.pipelineId ? <Link to={`/pipelines/${row.pipelineId}`}>{row.name}</Link> : row.name}
                  </td>
                </FullText>
                <td className="mono" data-label="Writes to">
                  {row.writesTo}
                </td>
                {/* The reason a table was left out is the point of the list: it wraps, never cut. */}
                <td className={`reason ${TONE[row.state]}`.trim()} data-label="Result">
                  {resultText(row)}
                  {row.retry && row.state === 'out' && (
                    <>
                      {' '}
                      <button
                        type="button"
                        className="link"
                        aria-label={`Try again: ${row.table}`}
                        onClick={() => onRetrySchema(row.table)}
                      >
                        Try again
                      </button>
                    </>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableScroll>
      <ListFoot shown={rows.length} total={rows.length} noun={['table', 'tables']} />
    </div>
  )
}
