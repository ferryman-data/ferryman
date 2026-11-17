import type { EnumOption, Pipeline } from '../api/client'
import { statusLabel } from '../lib/runs'
import Select from './Select'
import DensityToggle from './DensityToggle'
import RefreshButton from './RefreshButton'

interface Props {
  statuses: EnumOption[]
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
  statuses,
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
            ...statuses.map((s) => ({
              value: s.value,
              label: statusLabel(s.value),
              description: s.description,
            })),
          ]}
          onChange={onStatus}
        />
      </div>
      <div className="list-actions">
        <DensityToggle />
        <RefreshButton what="runs" onRefresh={onRefresh} />
      </div>
    </div>
  )
}
