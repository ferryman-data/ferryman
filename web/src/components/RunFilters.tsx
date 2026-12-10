import type { Pipeline } from '../api/client'
import { RUN_FILTERS } from '../lib/runs'
import DateRange from './DateRange'
import Select from './Select'
import RefreshButton from './RefreshButton'

interface Props {
  // One of RUN_FILTERS' values, or '' for every run.
  status: string
  onStatus: (v: string) => void
  // Omitted on the pipeline detail page, where the pipeline is already fixed.
  pipelines?: Pipeline[]
  pipelineId?: string
  onPipeline?: (v: string) => void
  // The days the runs were queued between, both included, as the address holds them: '' for
  // no bound.
  from: string
  onFrom: (v: string) => void
  to: string
  onTo: (v: string) => void
  // Reads the runs again, as filtered and paged; resolves once they have answered.
  onRefresh: () => Promise<unknown>
  // Given while the list shows one run alone (a pipeline's schema history opened it): the way
  // back to every run, in place of the filters.
  onAllRuns?: () => void
}

export default function RunFilters({
  status,
  onStatus,
  pipelines,
  pipelineId,
  onPipeline,
  from,
  onFrom,
  to,
  onTo,
  onRefresh,
  onAllRuns,
}: Props) {
  // One run is shown alone: nothing narrows it, and the way back is to every run.
  if (onAllRuns)
    return (
      <div className="table-filters">
        <div className="pager-filter">
          <span>Showing one run</span>
          <button type="button" className="btn-ghost" onClick={onAllRuns}>
            Show all runs
          </button>
        </div>
        <div className="list-actions">
          <RefreshButton what="runs" onRefresh={onRefresh} />
        </div>
      </div>
    )
  return (
    <div className="table-filters">
      {pipelines && onPipeline && (
        <div className="pager-filter">
          <span>Pipeline</span>
          <Select
            ariaLabel="Filter by pipeline"
            value={pipelineId ?? ''}
            placeholder="All pipelines"
            options={[
              { value: '', label: 'All pipelines' },
              ...pipelines.map((p) => ({ value: p.id, label: p.name })),
            ]}
            onChange={onPipeline}
          />
        </div>
      )}
      <div className="pager-filter">
        <span>Status</span>
        <Select
          ariaLabel="Filter by status"
          value={status}
          placeholder="All statuses"
          options={[
            { value: '', label: 'All statuses' },
            ...RUN_FILTERS.map((f) => ({ value: f.value, label: f.label })),
          ]}
          onChange={onStatus}
        />
      </div>
      <DateRange from={from} to={to} onFrom={onFrom} onTo={onTo} />
      <div className="list-actions">
        <RefreshButton what="runs" onRefresh={onRefresh} />
      </div>
    </div>
  )
}
