import { useState } from 'react'
import type { CatalogOptions } from '../api/client'
import Select from './Select'
import {
  INTERVAL_PRESETS,
  MIN_INTERVAL_PRESETS,
  SLA_PRESETS,
  toSeconds,
} from '../lib/schedule'

interface Props {
  options: CatalogOptions
  scheduleType: string
  intervalSeconds: number
  slaSeconds: number
  minIntervalSeconds: number
  onScheduleType: (v: string) => void
  onInterval: (s: number) => void
  onSla: (s: number) => void
  onMinInterval: (s: number) => void
}

// One preset row + custom value/unit pair. Used for the fixed interval, the SLA
// target and the SLA floor so all three behave identically.
function DurationField({
  label,
  hint,
  presets,
  seconds,
  onChange,
}: {
  label: string
  hint?: string
  presets: { label: string; seconds: number }[]
  seconds: number
  onChange: (s: number) => void
}) {
  // A stored value that matches no preset starts as the custom value, or the current
  // schedule would show as nothing selected.
  const custom = presets.some((pr) => pr.seconds === seconds) ? null : seconds
  const [customValue, setCustomValue] = useState(() =>
    custom === null ? '' : String(custom % 3600 === 0 ? custom / 3600 : custom / 60),
  )
  const [unit, setUnit] = useState<'minutes' | 'hours'>(() =>
    custom !== null && custom % 3600 === 0 ? 'hours' : 'minutes',
  )

  const applyCustom = (value: string, u: 'minutes' | 'hours') => {
    setCustomValue(value)
    setUnit(u)
    const n = Number(value)
    if (value !== '' && Number.isFinite(n) && n > 0) onChange(toSeconds(n, u))
  }

  return (
    <div className="interval">
      <div className="label">{label}</div>
      {hint && <p className="muted small">{hint}</p>}
      <div className="chip-presets">
        {presets.map((pr) => (
          <button
            key={pr.seconds}
            type="button"
            className={customValue === '' && seconds === pr.seconds ? 'preset on' : 'preset'}
            onClick={() => {
              setCustomValue('')
              onChange(pr.seconds)
            }}
          >
            {pr.label}
          </button>
        ))}
      </div>
      <div className="field-pair">
        <label>
          Custom
          <input
            type="number"
            min={1}
            placeholder="e.g. 45"
            value={customValue}
            onChange={(e) => applyCustom(e.target.value, unit)}
          />
        </label>
        <label>
          Unit
          <Select
            ariaLabel="Unit"
            value={unit}
            options={[
              { value: 'minutes', label: 'minutes' },
              { value: 'hours', label: 'hours' },
            ]}
            onChange={(v) => applyCustom(customValue, v as 'minutes' | 'hours')}
          />
        </label>
      </div>
    </div>
  )
}

// Shared by the create wizard's Schedule step and the pipeline edit form so both
// present schedules identically.
export default function ScheduleFields(p: Props) {
  return (
    <>
      {p.options.schedule_types.map((o) => (
          <label
            key={o.value}
            className={p.scheduleType === o.value ? 'option-card on' : 'option-card'}
          >
            <input
              type="radio"
              name="schedule"
              checked={p.scheduleType === o.value}
              onChange={() => p.onScheduleType(o.value)}
            />
            <span>
              <span className="t mono">{o.value}</span>
              <span className="d">{o.description}</span>
            </span>
          </label>
        ))}

      {p.scheduleType === 'FIXED_INTERVAL' && (
        <DurationField
          label="Run every"
          presets={INTERVAL_PRESETS}
          seconds={p.intervalSeconds}
          onChange={p.onInterval}
        />
      )}

      {p.scheduleType === 'SLA_DRIVEN' && (
        <>
          <DurationField
            label="Data no staler than"
            hint="The scheduler aims to finish a run within this window, allowing for how long the last run took."
            presets={SLA_PRESETS}
            seconds={p.slaSeconds}
            onChange={p.onSla}
          />
          <DurationField
            label="But no more often than every"
            hint="A floor between runs, so a fast pipeline doesn't run back-to-back."
            presets={MIN_INTERVAL_PRESETS}
            seconds={p.minIntervalSeconds}
            onChange={p.onMinInterval}
          />
        </>
      )}
    </>
  )
}
