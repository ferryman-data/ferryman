import type { RunStats } from '../api/client'
import { shortWhen } from '../lib/runs'

const count = (n: number) => n.toLocaleString('en-US')

// The four record totals, one rule wherever they show: sums over the successful runs still kept,
// added up by the API (a pipeline's on its detail page, the tenant's on Overview). Cells of a metric strip;
// null while the stats load.
export default function RecordTotals({ stats }: { stats: RunStats | null }) {
  const value = (n: number | undefined) => (stats && n !== undefined ? count(n) : '—')
  const runs = stats
    ? `${count(stats.succeeded_runs)} successful ${stats.succeeded_runs === 1 ? 'run' : 'runs'}`
    : ''
  // Older runs may have been purged (FERRYMAN_RUN_RETENTION_DAYS), so the totals say where
  // they start rather than reading as all-time.
  const counted = stats?.counted_since ? `${runs} since ${shortWhen(stats.counted_since)}` : runs
  const changes = !stats
    ? ''
    : stats.changes_counted_since
      ? `since ${shortWhen(stats.changes_counted_since)}`
      : stats.succeeded_runs > 0
        ? 'not recorded yet'
        : runs
  return (
    <>
      <div className="cell">
        <div className="k">Records read</div>
        <div className="n">{value(stats?.records_read)}</div>
        <div className="sub">{counted}</div>
      </div>
      <div className="cell">
        <div className="k">Inserted</div>
        <div className="n">{value(stats?.records_inserted)}</div>
        <div className="sub">{changes}</div>
      </div>
      <div className="cell">
        <div className="k">Updated</div>
        <div className="n">{value(stats?.records_updated)}</div>
        <div className="sub">{changes}</div>
      </div>
      <div className="cell">
        <div className="k">Deleted</div>
        <div className="n">{value(stats?.records_deleted)}</div>
        <div className="sub">{changes}</div>
      </div>
    </>
  )
}
