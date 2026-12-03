import type { Pipeline } from '../api/client'
import { RUN_FILTERS } from '../lib/runs'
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
  // Reads the runs again, as filtered and paged; resolves once they have answered.
  onRefresh: () => Promise<unknown>
}

export default function RunFilters({
  status,
  onStatus,
  pipelines,
  pipelineId,
  onPipeline,
  onRefresh,
}: Props) {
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
      <div className="list-actions">
        <RefreshButton what="runs" onRefresh={onRefresh} />
      </div>
    </div>
  )
}
