import type { EnumOption, Pipeline } from '../api/client'

interface Props {
  statuses: EnumOption[]
  status: string
  onStatus: (v: string) => void
  // Omitted on the pipeline detail page, where the pipeline is already fixed.
  pipelines?: Pipeline[]
  pipelineId?: string
  onPipeline?: (v: string) => void
}

export default function RunFilters({
  statuses,
  status,
  onStatus,
  pipelines,
  pipelineId,
  onPipeline,
}: Props) {
  return (
    <div className="table-filters">
      {pipelines && onPipeline && (
        <label className="pager-filter">
          Pipeline
          <select value={pipelineId ?? ''} onChange={(e) => onPipeline(e.target.value)}>
            <option value="">All pipelines</option>
            {pipelines.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </label>
      )}
      <label className="pager-filter">
        Status
        <select value={status} onChange={(e) => onStatus(e.target.value)}>
          <option value="">All statuses</option>
          {statuses.map((s) => (
            <option key={s.value} value={s.value} title={s.description}>
              {s.value}
            </option>
          ))}
        </select>
      </label>
    </div>
  )
}
