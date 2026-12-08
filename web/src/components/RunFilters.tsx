import type { Pipeline } from '../api/client'
import { MAX_RUN_FLOOR, RUN_FILTERS, runFloor } from '../lib/runs'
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
  // The fewest rows a run extracted and the fewest seconds it took, as the address holds them:
  // '' for no floor.
  minRows: string
  onMinRows: (v: string) => void
  minSeconds: string
  onMinSeconds: (v: string) => void
  // Reads the runs again, as filtered and paged; resolves once they have answered.
  onRefresh: () => Promise<unknown>
}

// A floor on the list: a whole number, shown only while it is one the list is filtered by. A
// keystroke that would make it anything else (a sign, a fraction, a number past the API's) is
// not taken, so the box never shows a floor the list does not have.
function FloorFilter({
  word,
  ariaLabel,
  value,
  onChange,
}: {
  word: string
  ariaLabel: string
  value: string
  onChange: (value: string) => void
}) {
  return (
    <label className="pager-filter">
      <span>{word}</span>
      <input
        className="floor-filter"
        type="number"
        inputMode="numeric"
        min={0}
        max={MAX_RUN_FLOOR}
        step={1}
        aria-label={ariaLabel}
        value={runFloor(value) === undefined ? '' : value}
        onChange={(e) => {
          const typed = e.target.value
          // What the browser can't read as a number ("1e") it gives as empty: not a cleared box.
          if (typed === '' ? !e.target.validity.badInput : runFloor(typed) !== undefined) onChange(typed)
        }}
      />
    </label>
  )
}

export default function RunFilters({
  status,
  onStatus,
  pipelines,
  pipelineId,
  onPipeline,
  minRows,
  onMinRows,
  minSeconds,
  onMinSeconds,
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
      <FloorFilter
        word="Min rows"
        ariaLabel="Only runs that extracted at least this many rows"
        value={minRows}
        onChange={onMinRows}
      />
      <FloorFilter
        word="Min seconds"
        ariaLabel="Only runs that took at least this many seconds"
        value={minSeconds}
        onChange={onMinSeconds}
      />
      <div className="list-actions">
        <RefreshButton what="runs" onRefresh={onRefresh} />
      </div>
    </div>
  )
}
