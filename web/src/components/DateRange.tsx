import { CloseIcon } from './ActionIcons'
import DateField from './DateField'
import Tooltip from './Tooltip'

// One end of the range: a date box (DateField), and beside it, while a day is picked, a button
// that takes the day off again. A date box has no way to be emptied that it shows: only the
// Delete key.
function Day({
  word,
  value,
  min,
  max,
  onChange,
}: {
  word: 'From' | 'To'
  value: string
  min?: string
  max?: string
  onChange: (day: string) => void
}) {
  return (
    <div className="pager-filter">
      <span>{word}</span>
      <DateField aria-label={`${word} this day`} value={value} min={min} max={max} onValue={onChange} />
      {value && (
        <Tooltip text="Clear">
          <button
            type="button"
            className="btn-icon"
            aria-label={`Clear the ${word} day`}
            onClick={() => onChange('')}
          >
            <CloseIcon />
          </button>
        </Tooltip>
      )}
    </div>
  )
}

// A list's date range, From and To: whole days in the viewer's own time zone, each bounded by the
// other so the range can't be picked backwards, and each cleared by the button beside it. The
// page sends them as instants (lib/days.ts).
export default function DateRange({
  from,
  to,
  onFrom,
  onTo,
}: {
  // Each a day as the browser's date box gives it (2026-12-10), or '' for none.
  from: string
  to: string
  onFrom: (day: string) => void
  onTo: (day: string) => void
}) {
  return (
    <div className="date-range">
      <Day word="From" value={from} max={to || undefined} onChange={onFrom} />
      <Day word="To" value={to} min={from || undefined} onChange={onTo} />
    </div>
  )
}
