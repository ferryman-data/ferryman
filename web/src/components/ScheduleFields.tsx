import { useEffect, useId, useRef, useState } from 'react'
import type { CatalogOptions } from '../api/client'
import Segmented from './Segmented'
import FieldHelp from './FieldHelp'
import { ChosenMark, CloseIcon, PlusIcon } from './ActionIcons'
import Select from './Select'
import TimeField from './TimeField'
import Tooltip from './Tooltip'
import {
  DAYS,
  INTERVAL_PRESETS,
  MAX_RETRIES,
  MAX_TIMES,
  MAX_RETRY_DELAY_SECONDS,
  MAX_RUN_TIMEOUT_SECONDS,
  MIN_INTERVAL_PRESETS,
  RETRY_DELAY_PRESETS,
  RUN_TIMEOUT_PRESETS,
  SLA_PRESETS,
  formatSeconds,
  retryProblem,
  retryText,
  scheduleTypeName,
  timeZoneNames,
  toSeconds,
} from '../lib/schedule'
import type { TimedSchedule } from '../lib/schedule'
import type { OnInvalid } from '../lib/invalidFields'

interface Props {
  options: CatalogOptions
  scheduleType: string
  intervalSeconds: number
  slaSeconds: number
  minIntervalSeconds: number
  timed: TimedSchedule
  onTimed: (t: TimedSchedule) => void
  onScheduleType: (v: string) => void
  onInterval: (s: number) => void
  onSla: (s: number) => void
  onMinInterval: (s: number) => void
  // Told of a custom value that isn't applied (lib/invalidFields.ts), so the form can hold its save.
  onInvalid?: OnInvalid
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
  minSeconds,
  onInvalid,
}: {
  label: string
  hint?: string
  presets: { label: string; seconds: number }[]
  seconds: number | null
  onChange: (s: number) => void
  defaultLabel?: string
  onDefault?: () => void
  maxSeconds?: number
  minSeconds?: number
  onInvalid?: OnInvalid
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
  // The browser's word for text it can't read as a number ("-", "1e"): the value is then ''.
  const [unreadable, setUnreadable] = useState(false)
  // A box being typed in is not told it is wrong until it is left.
  const [left, setLeft] = useState(false)
  // The custom box and its unit show only once Custom is chosen (or a stored value is one): three
  // of these on a screen showed nine controls for three values. `true` is "opened by a press",
  // which takes the focus to the box; a stored custom value opens it without.
  const [customOpen, setCustomOpen] = useState<boolean | 'stored'>(custom !== null && 'stored')
  const labelId = useId()
  const errorId = useId()
  const customId = useId()
  const customInput = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (customOpen === true) customInput.current?.focus()
  }, [customOpen])

  // What the box shows and `seconds` doesn't hold. Empty is fine while a choice beside it holds.
  const held = seconds === null || presets.some((pr) => pr.seconds === seconds)
  const refused =
    Boolean(customOpen) &&
    (tooLong || unreadable || (customValue === '' ? !held : !(Number(customValue) > 0)))
  useEffect(() => {
    onInvalid?.(label, refused)
    // The box goes with its text when the field does, and comes back showing what is held.
    return () => onInvalid?.(label, false)
  }, [label, refused, onInvalid])
  const shownError = tooLong || (refused && left)

  const closeCustom = () => {
    setCustomValue('')
    setTooLong(false)
    setUnreadable(false)
    setLeft(false)
    setCustomOpen(false)
  }

  const applyCustom = (value: string, u: 'minutes' | 'hours') => {
    setCustomValue(value)
    setUnit(u)
    const n = Number(value)
    const over = maxSeconds !== undefined && value !== '' && toSeconds(n, u, minSeconds) > maxSeconds
    setTooLong(over)
    if (value !== '' && Number.isFinite(n) && n > 0 && !over) onChange(toSeconds(n, u, minSeconds))
  }

  return (
    // A group named by its label: the forms show up to three of these at once, each with
    // its own "1h" or "Custom".
    <div className="interval" role="group" aria-labelledby={labelId}>
      <div className="label" id={labelId}>
        {label}
      </div>
      {hint && <FieldHelp id={`${labelId}-help`} text={hint} />}
      <div className="chip-presets">
        {defaultLabel && onDefault && (
          <button
            type="button"
            className={customValue === '' && seconds === null ? 'preset on' : 'preset'}
            aria-pressed={customValue === '' && seconds === null}
            onClick={() => {
              closeCustom()
              onDefault()
            }}
          >
            {customValue === '' && seconds === null && <ChosenMark />}
            {defaultLabel}
          </button>
        )}
        {presets.map((pr) => (
          <button
            key={pr.seconds}
            type="button"
            className={customValue === '' && seconds === pr.seconds ? 'preset on' : 'preset'}
            aria-pressed={customValue === '' && seconds === pr.seconds}
            onClick={() => {
              closeCustom()
              onChange(pr.seconds)
            }}
          >
            {customValue === '' && seconds === pr.seconds && <ChosenMark />}
            {pr.label}
          </button>
        ))}
        {/* Chosen once a value is typed: until then the preset before it still holds. */}
        <button
          type="button"
          className={customValue !== '' ? 'preset on' : 'preset'}
          aria-pressed={customValue !== ''}
          aria-expanded={Boolean(customOpen)}
          aria-controls={customOpen ? customId : undefined}
          onClick={() => setCustomOpen(true)}
        >
          {customValue !== '' && <ChosenMark />}
          {customValue !== '' ? 'Custom' : 'Custom…'}
        </button>
      </div>
      {customOpen && (
        <div className="field-pair" id={customId}>
          <label>
            Custom
            <input
              type="number"
              ref={customInput}
              min={1}
              placeholder="e.g. 45"
              value={customValue}
              aria-invalid={shownError || undefined}
              aria-describedby={shownError ? errorId : undefined}
              onChange={(e) => applyCustom(e.target.value, unit)}
              // React sends no change for text the browser can't read typed into an empty box: the
              // value was '' and still is.
              onInput={(e) => setUnreadable(e.currentTarget.validity.badInput)}
              onBlur={() => setLeft(true)}
            />
          </label>
          <div className="seg-field">
            <span>Unit</span>
            <Segmented
              name={`${labelId}-unit`}
              ariaLabel="Unit"
              value={unit}
              options={[
                { value: 'minutes', label: 'minutes' },
                { value: 'hours', label: 'hours' },
              ]}
              onChange={(v) => applyCustom(customValue, v as 'minutes' | 'hours')}
            />
          </div>
        </div>
      )}
      {shownError && (
        <p className="error small" role="alert" id={errorId}>
          {tooLong && maxSeconds !== undefined
            ? `At most ${formatSeconds(maxSeconds)}; this value isn't applied.`
            : "A number above 0; this value isn't applied."}
        </p>
      )}
    </div>
  )
}

// TIME_OF_DAY: times of day, the days they apply to and the zone they are read in, each a field
// of its own. Never an expression to type.
function TimedFields({ timed, onChange }: { timed: TimedSchedule; onChange: (t: TimedSchedule) => void }) {
  const id = useId()
  const added = useRef(false)
  const last = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (added.current) last.current?.focus()
    added.current = false
  }, [timed.times.length])
  const setTime = (i: number, value: string) =>
    onChange({ ...timed, times: timed.times.map((at, j) => (j === i ? value : at)) })
  return (
    <>
      <fieldset className="option-group">
        <legend className="label">
          Run at<span aria-hidden="true"> *</span>
          <span className="visually-hidden"> (required)</span>
        </legend>
        <div className="time-list">
          {timed.times.map((at, i) => (
            // Keyed by place: a time has no identity but where it stands in the list.
            <div className="time-row" key={i}>
              <TimeField
                className="time-input"
                aria-label={`Time ${i + 1}`}
                aria-describedby={`${id}-times`}
                ref={i === timed.times.length - 1 ? last : undefined}
                value={at}
                required
                onValue={(to) => setTime(i, to)}
              />
              {timed.times.length > 1 && (
                <Tooltip text="Remove">
                  <button
                    type="button"
                    className="btn-icon danger"
                    aria-label={`Remove time ${i + 1}${at ? `, ${at}` : ''}`}
                    onClick={() => onChange({ ...timed, times: timed.times.filter((_, j) => j !== i) })}
                  >
                    <CloseIcon />
                  </button>
                </Tooltip>
              )}
            </div>
          ))}
        </div>
        {timed.times.length < MAX_TIMES && (
          <button
            type="button"
            className="btn-ghost"
            onClick={() => {
              added.current = true
              onChange({ ...timed, times: [...timed.times, ''] })
            }}
          >
            <PlusIcon />
            Add time
          </button>
        )}
        <FieldHelp
          id={`${id}-times`}
          text="In the time zone below. A time missed while it was paused or still running runs once, as soon as it can."
        />
      </fieldset>
      <fieldset className="option-group">
        <legend className="label">
          On<span aria-hidden="true"> *</span>
          <span className="visually-hidden"> (required)</span>
        </legend>
        <div className="radio-row days">
          {DAYS.map((day) => (
            <label key={day.value} className="radio-inline">
              <input
                type="checkbox"
                checked={timed.days.includes(day.value)}
                onChange={(e) =>
                  onChange({
                    ...timed,
                    days: e.target.checked
                      ? [...timed.days, day.value]
                      : timed.days.filter((d) => d !== day.value),
                  })
                }
              />
              {day.label}
            </label>
          ))}
        </div>
      </fieldset>
      <div className="field">
        <label htmlFor={`${id}-zone`}>
          <span>
            Time zone<span aria-hidden="true"> *</span>
          </span>
        </label>
        <Select
          id={`${id}-zone`}
          value={timed.timeZone}
          options={timeZoneNames(timed.timeZone).map((zone) => ({ value: zone, label: zone }))}
          onChange={(zone) => onChange({ ...timed, timeZone: zone })}
          describedBy={`${id}-zone-help`}
          required
        />
        <FieldHelp
          id={`${id}-zone-help`}
          text="The times follow this zone's clock through daylight saving. A time the clocks skip runs later by what they moved; one that happens twice runs the first time."
        />
      </div>
    </>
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
            <span className="t">{scheduleTypeName(o.value)}</span>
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
          onInvalid={p.onInvalid}
        />
      )}

      {p.scheduleType === 'TIME_OF_DAY' && <TimedFields timed={p.timed} onChange={p.onTimed} />}

      {p.scheduleType === 'SLA_DRIVEN' && (
        <>
          <DurationField
            label="Data no staler than"
            hint="The scheduler aims to finish a run within this window, allowing for how long the last run took."
            presets={SLA_PRESETS}
            seconds={p.slaSeconds}
            onChange={p.onSla}
            onInvalid={p.onInvalid}
          />
          <DurationField
            label="But no more often than every"
            hint="A floor between runs, so a fast pipeline doesn't run back-to-back."
            presets={MIN_INTERVAL_PRESETS}
            seconds={p.minIntervalSeconds}
            onChange={p.onMinInterval}
            onInvalid={p.onInvalid}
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
  onInvalid,
}: {
  options: CatalogOptions
  seconds: number | null
  onChange: (s: number | null) => void
  onInvalid?: OnInvalid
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
      onInvalid={onInvalid}
    />
  )
}

const RETRIES = 'Retries after a failure'

// Beside the time limit in the wizard and the edit form. A count that isn't a whole number in range
// is shown, said so on blur, and not applied, as the row cap is.
export function RetryFields({
  retries,
  delaySeconds,
  onRetries,
  onDelay,
  onInvalid,
}: {
  retries: number
  delaySeconds: number
  onRetries: (n: number) => void
  onDelay: (s: number) => void
  onInvalid?: OnInvalid
}) {
  const [text, setText] = useState(String(retries))
  const [invalid, setInvalid] = useState(false)
  const hintId = useId()
  const errorId = useId()
  const fits = (value: string) => {
    const n = Number(value)
    return value !== '' && Number.isInteger(n) && n >= 0 && n <= MAX_RETRIES
  }
  const apply = (value: string) => {
    setText(value)
    if (fits(value)) {
      setInvalid(false)
      onRetries(Number(value))
    }
  }
  const refused = !fits(text)
  useEffect(() => {
    onInvalid?.(RETRIES, refused)
    return () => onInvalid?.(RETRIES, false)
  }, [refused, onInvalid])
  const problem = retryProblem(retries, delaySeconds)
  return (
    <>
      <div className="field">
        <label>
          {RETRIES}
          <input
            className="short"
            type="number"
            inputMode="numeric"
            min={0}
            max={MAX_RETRIES}
            step={1}
            value={text}
            aria-describedby={invalid ? `${hintId} ${errorId}` : hintId}
            aria-invalid={invalid || undefined}
            onChange={(e) => apply(e.target.value)}
            onBlur={() => setInvalid(!fits(text))}
          />
        </label>
        <FieldHelp
          id={hintId}
          text={
            retries === 0
              ? 'A failed run fails for good at once.'
              : `${retryText(retries, delaySeconds)}: each wait is twice the one before.`
          }
        />
        {invalid && (
          <p className="error small" role="alert" id={errorId}>
            A whole number from 0 to {MAX_RETRIES}; this value isn't applied.
          </p>
        )}
      </div>
      {retries > 0 && (
        <DurationField
          label="First retry after"
          presets={RETRY_DELAY_PRESETS}
          seconds={delaySeconds}
          onChange={onDelay}
          maxSeconds={MAX_RETRY_DELAY_SECONDS}
          minSeconds={1}
          onInvalid={onInvalid}
        />
      )}
      {problem && (
        <p className="error small" role="alert">
          {problem}
        </p>
      )}
    </>
  )
}
