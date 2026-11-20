import type { RunStats } from '../api/client'
import { shortWhen } from '../lib/runs'
import MetricCell from './MetricCell'

const count = (n: number) => n.toLocaleString('en-US')

// The four record totals, one rule wherever they show: sums over the successful runs still kept,
// added up by the API (a pipeline's on its detail page, the tenant's on Overview). Cells of a metric strip;
// null while the stats load, or after they failed to (`failed`: "not loaded", never a bar that waits).
export default function RecordTotals({
  stats,
  failed = false,
}: {
  stats: RunStats | null
  failed?: boolean
}) {
  const loading = stats === null && !failed
  // Nothing has succeeded, so nothing was counted: a dash, not a zero that reads as a measurement,
  // and the reason said once, under the first.
  const none = stats?.succeeded_runs === 0
  const value = (n: number | undefined) => (stats && n !== undefined && !none ? count(n) : '—')
  const runs = stats
    ? `${count(stats.succeeded_runs)} successful ${stats.succeeded_runs === 1 ? 'run' : 'runs'}`
    : 'not loaded'
  // Older runs may have been purged (FERRYMAN_RUN_RETENTION_DAYS), so the totals say where
  // they start rather than reading as all-time.
  const counted = none
    ? 'no successful run yet'
    : stats?.counted_since
      ? `${runs} since ${shortWhen(stats.counted_since)}`
      : runs
  const changes = !stats
    ? 'not loaded'
    : stats.changes_counted_since
      ? `since ${shortWhen(stats.changes_counted_since)}`
      : stats.succeeded_runs > 0
        ? 'not recorded yet'
        : ''
  return (
    <>
      <MetricCell label="Records read" value={value(stats?.records_read)} sub={counted} loading={loading} />
      <MetricCell label="Inserted" value={value(stats?.records_inserted)} sub={changes} loading={loading} />
      <MetricCell label="Updated" value={value(stats?.records_updated)} sub={changes} loading={loading} />
      <MetricCell label="Deleted" value={value(stats?.records_deleted)} sub={changes} loading={loading} />
    </>
  )
}
