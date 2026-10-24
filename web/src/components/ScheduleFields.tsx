import { useId, useState } from 'react'
import type { CatalogOptions } from '../api/client'
import Select from './Select'
import {
  INTERVAL_PRESETS,
  MAX_RUN_TIMEOUT_SECONDS,
  MIN_INTERVAL_PRESETS,
  RUN_TIMEOUT_PRESETS,
  SLA_PRESETS,
  formatSeconds,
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
// target, the SLA floor and the run time limit so all four behave identically.
// With defaultLabel, a first chip stands for "not set" (seconds null).
function DurationField({
  label,
  hint,
  presets,
  seconds,
  onChange,
  defaultLabel,
  onDefault,
  maxSeconds,
}: {
  label: string
  hint?: string
  presets: { label: string; seconds: number }[]
  seconds: number | null
  onChange: (s: number) => void
  defaultLabel?: string
  onDefault?: () => void
  maxSeconds?: number
}) {
  // A stored value that matches no preset starts as the custom value, or the current
  // schedule would show as nothing selected.
  const custom = seconds === null || presets.some((pr) => pr.seconds === seconds) ? null : seconds
  const [customValue, setCustomValue] = useState(() =>
    custom === null ? '' : String(custom % 3600 === 0 ? custom / 3600 : custom / 60),
  )
  const [unit, setUnit] = useState<'minutes' | 'hours'>(() =>
    custom !== null && custom % 3600 === 0 ? 'hours' : 'minutes',
  )
  const [tooLong, setTooLong] = useState(false)
  const labelId = useId()

  const applyCustom = (value: string, u: 'minutes' | 'hours') => {
    setCustomValue(value)
    setUnit(u)
    const n = Number(value)
    const over = maxSeconds !== undefined && value !== '' && toSeconds(n, u) > maxSeconds
    setTooLong(over)
    if (value !== '' && Number.isFinite(n) && n > 0 && !over) onChange(toSeconds(n, u))
  }

  return (
    // A group named by its label: the forms show up to three of these at once, each with
    // its own "1h" or "Custom".
    <div className="interval" role="group" aria-labelledby={labelId}>
      <div className="label" id={labelId}>
        {label}
      </div>
      {hint && <p className="muted small">{hint}</p>}
      <div className="chip-presets">
        {defaultLabel && onDefault && (
          <button
            type="button"
            className={customValue === '' && seconds === null ? 'preset on' : 'preset'}
            onClick={() => {
              setCustomValue('')
              setTooLong(false)
              onDefault()
            }}
          >
            {defaultLabel}
          </button>
        )}
        {presets.map((pr) => (
          <button
            key={pr.seconds}
            type="button"
            className={customValue === '' && seconds === pr.seconds ? 'preset on' : 'preset'}
            onClick={() => {
              setCustomValue('')
              setTooLong(false)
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
      {tooLong && maxSeconds !== undefined && (
        <p className="error small" role="alert">
          At most {formatSeconds(maxSeconds)}; this value isn't applied.
        </p>
      )}
    </div>
  )
}

// Shared by the create wizard's Schedule step and the pipeline edit form so both
// present schedules identically.
export default function ScheduleFields(p: Props) {
  return (
    <>
      {p.options.schedule_types.map((o) => (
        <label key={o.value} className={p.scheduleType === o.value ? 'option-card on' : 'option-card'}>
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

// Beside the schedule in the wizard and the edit form; null is the deployment's default.
export function RunTimeoutField({
  options,
  seconds,
  onChange,
}: {
  options: CatalogOptions
  seconds: number | null
  onChange: (s: number | null) => void
}) {
  return (
    <DurationField
      label="Stop a run after"
      hint="A run still going after this long is stopped and fails, and is retried like any failed run."
      presets={RUN_TIMEOUT_PRESETS}
      seconds={seconds}
      onChange={onChange}
      defaultLabel={`Default (${formatSeconds(options.run_timeout_default_seconds)})`}
      onDefault={() => onChange(null)}
      maxSeconds={MAX_RUN_TIMEOUT_SECONDS}
    />
  )
}
