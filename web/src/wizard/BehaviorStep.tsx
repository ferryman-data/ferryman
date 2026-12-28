import { behaviorName } from '../lib/behaviorTags'
import { useEffect, useId, useState } from 'react'
import type { CatalogOptions } from '../api/client'
import Notice from '../components/Notice'
import Select from '../components/Select'
import { MAX_ROWS_PER_RUN } from '../lib/schedule'
import { CHANGE_READS, withheldText } from './matrix'
import FieldHelp from '../components/FieldHelp'
import { LINEAGE, LINEAGE_LATER, lineageList } from '../lib/lineage'

interface EnumOpt {
  value: string
  description: string
}

interface Props {
  options: CatalogOptions
  readStrategy: string
  writeMode: string
  deleteStrategy: string
  typeChange: string
  cursorColumn: string
  // What the cursor can be: the source's choices, else every column.
  cursorColumns: string[]
  // A choice's own words, by column (several tables: how many of them have it); else its name.
  cursorLabels?: Record<string, string>
  // The choices are still being read: said in the select, which waits for them.
  cursorLoading?: string
  // Tables whose columns couldn't be read, so offer no cursor (several tables): said under the
  // cursor, with a way to read them again.
  cursorUnread?: { text: string; onRetry: () => void }
  readReason: (v: string) => string | null
  writeReason: (v: string) => string | null
  deleteReason: (v: string) => string | null
  onRead: (v: string) => void
  onWrite: (v: string) => void
  onDelete: (v: string) => void
  onTypeChange: (v: string) => void
  onCursor: (v: string) => void
  // The most rows one INCREMENTAL run reads; null: no cap.
  maxRowsPerRun: number | null
  onMaxRowsPerRun: (n: number | null) => void
  // Whether the row cap's text is something other than a cap: the value applied is then an
  // earlier one, which the wizard must not go on with.
  onRowCapInvalid?: (invalid: boolean) => void
  // Why the pipeline can't have a row cap (a key the source can't prove): said in the field's place.
  noRowCap?: string
  cdcPrerequisites?: string[]
  // The lineage columns chosen (#451), and whether the pipeline may already have written rows
  // (the edit form), which a column turned on now leaves empty.
  lineage: string[]
  onLineage: (v: string[]) => void
  existing?: boolean
}

// One switch per lineage column, each with what it adds under its name.
function LineageFields({
  chosen,
  onChange,
  existing,
}: {
  chosen: string[]
  onChange: (v: string[]) => void
  existing?: boolean
}) {
  const id = useId()
  return (
    <fieldset className="option-group" aria-describedby={existing ? `${id}-later` : undefined}>
      <legend className="label">Lineage columns</legend>
      {LINEAGE.map((l) => (
        <div key={l.value} className="field toggle-field">
          <span className="toggle-text">
            <span className="field-name">
              <label htmlFor={`${id}-${l.value}`} className="field-label">
                {l.title}
              </label>
            </span>
            <FieldHelp id={`${id}-${l.value}-help`} text={l.help} />
          </span>
          <span className="switch">
            <input
              id={`${id}-${l.value}`}
              type="checkbox"
              role="switch"
              aria-describedby={`${id}-${l.value}-help`}
              checked={chosen.includes(l.value)}
              onChange={(e) =>
                onChange(
                  lineageList(e.target.checked ? [...chosen, l.value] : chosen.filter((c) => c !== l.value)),
                )
              }
            />
            <span className="track" aria-hidden>
              <span className="knob" />
            </span>
          </span>
        </div>
      ))}
      {existing && <FieldHelp id={`${id}-later`} text={LINEAGE_LATER} />}
    </fieldset>
  )
}

function OptionCard({
  opt,
  selected,
  onPick,
  group,
}: {
  opt: EnumOpt
  selected: string
  onPick: (v: string) => void
  group: string
}) {
  return (
    <label className={selected === opt.value ? 'option-card on' : 'option-card'}>
      <input type="radio" name={group} checked={selected === opt.value} onChange={() => onPick(opt.value)} />
      <span>
        <span className="t">{behaviorName(opt.value)}</span>
        <span className="d">{opt.description}</span>
      </span>
    </label>
  )
}

// Empty is no cap. A value that isn't a whole number in range is shown, said so on blur, and not
// applied, as the duration fields do; the parent is told at once, since the cap it holds is then
// not the one in the field. `bad` is the browser's word for text a number field can't read
// (letters): its value is then '', which is not "no cap".
function RowCapField({
  rows,
  onChange,
  onInvalid,
}: {
  rows: number | null
  onChange: (n: number | null) => void
  onInvalid?: (invalid: boolean) => void
}) {
  const [text, setText] = useState(rows === null ? '' : String(rows))
  const [invalid, setInvalid] = useState(false)
  const [unreadable, setUnreadable] = useState(false)
  const fits = (value: string, bad: boolean) => {
    const n = Number(value)
    return !bad && (value === '' || (Number.isInteger(n) && n >= 1 && n <= MAX_ROWS_PER_RUN))
  }
  const apply = (value: string, bad: boolean) => {
    setText(value)
    setUnreadable(bad)
    const ok = fits(value, bad)
    onInvalid?.(!ok)
    if (ok) {
      setInvalid(false)
      onChange(value === '' ? null : Number(value))
    }
  }
  // The field goes with its text when the step or the read strategy changes, and comes back
  // showing the cap in state, which is valid: the parent must not stay held on what is gone.
  useEffect(() => () => onInvalid?.(false), [onInvalid])
  const hintId = useId()
  const errorId = useId()
  return (
    <div className="field">
      <label>
        Rows per run
        <input
          type="number"
          inputMode="numeric"
          min={1}
          step={1}
          placeholder="e.g. 1000000"
          value={text}
          aria-describedby={invalid ? `${hintId} ${errorId}` : hintId}
          aria-invalid={invalid || undefined}
          onChange={(e) => apply(e.target.value, e.target.validity.badInput)}
          // Text the browser can't read typed into the empty box is no change to React.
          onInput={(e) => apply(e.currentTarget.value, e.currentTarget.validity.badInput)}
          onBlur={() => setInvalid(!fits(text, unreadable))}
        />
      </label>
      <FieldHelp
        id={hintId}
        text="Empty reads everything new in one run. With a number, a run stops after that many rows and merges them, and the next run starts at once where it stopped, until it reaches the end. A lost connection then costs one run, not the whole backfill."
      />
      {invalid && (
        <p className="error small" role="alert" id={errorId}>
          A whole number from 1 to {MAX_ROWS_PER_RUN.toLocaleString('en-US')}; this value isn't applied.
        </p>
      )}
    </div>
  )
}

// Only valid options are offered. The reason functions narrow in the order the sections
// appear — source gates read strategy, read strategy gates write mode, and both gate delete
// handling — so a choice never removes an option above it, only below.
function OptionGroup({
  label,
  group,
  opts,
  selected,
  reason,
  onPick,
}: {
  label: string
  group: string
  opts: EnumOpt[]
  selected: string
  reason: (v: string) => string | null
  onPick: (v: string) => void
}) {
  const available = opts.filter((o) => reason(o.value) === null)
  const withheld = opts.filter((o) => reason(o.value) !== null)
  // A fieldset, so each radio is announced with its question: "MERGE, 1 of 3" belonged to
  // nothing, and two of the groups offer values that read alike.
  return (
    <fieldset className="option-group">
      <legend className="label">{label}</legend>
      {available.map((o) => (
        <OptionCard key={o.value} opt={o} group={group} selected={selected} onPick={onPick} />
      ))}
      {available.length === 0 && <p className="muted small">No option here works with the choices above.</p>}
      {/* The options stay hidden; why they are is said, or someone who came for CDC can't tell
          whether it is the table, the connector or their other choices. */}
      {withheld.length > 0 && (
        <p className="muted small withheld">
          Not offered here:{withheld.length > 1 ? <br /> : ' '}
          {withheld.map((o, i) => (
            <span key={o.value}>
              {i > 0 && <br />}
              {withheldText(o.value, reason(o.value) ?? '')}
            </span>
          ))}
        </p>
      )}
    </fieldset>
  )
}

export default function BehaviorStep(p: Props) {
  return (
    <>
      <OptionGroup
        label="Read strategy"
        group="read"
        opts={p.options.read_strategies}
        selected={p.readStrategy}
        reason={p.readReason}
        onPick={p.onRead}
      />
      {CHANGE_READS.includes(p.readStrategy) && p.cdcPrerequisites && p.cdcPrerequisites.length > 0 && (
        <Notice tone="warn" title={`${behaviorName(p.readStrategy)} needs, on the source:`}>
          <ul className="notice-list">
            {p.cdcPrerequisites.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </Notice>
      )}
      {p.readStrategy === 'INCREMENTAL' && (
        <label>
          <span>
            Cursor column<span aria-hidden="true"> *</span>
          </span>
          <Select
            value={p.cursorColumn}
            placeholder="Select a column…"
            loading={p.cursorLoading}
            options={p.cursorColumns.map((c) => ({ value: c, label: p.cursorLabels?.[c] ?? c }))}
            onChange={p.onCursor}
            required
          />
        </label>
      )}
      {p.readStrategy === 'INCREMENTAL' && p.cursorUnread && (
        <p className="muted" role="status">
          {p.cursorUnread.text}{' '}
          <button type="button" className="link" onClick={p.cursorUnread.onRetry}>
            Try again
          </button>
        </p>
      )}
      {p.readStrategy === 'INCREMENTAL' &&
        (p.noRowCap ? (
          <p className="muted small withheld">{p.noRowCap}</p>
        ) : (
          <RowCapField rows={p.maxRowsPerRun} onChange={p.onMaxRowsPerRun} onInvalid={p.onRowCapInvalid} />
        ))}
      <OptionGroup
        label="Write mode"
        group="write"
        opts={p.options.write_modes}
        selected={p.writeMode}
        reason={p.writeReason}
        onPick={p.onWrite}
      />
      <OptionGroup
        label="Delete handling"
        group="delete"
        opts={p.options.delete_strategies}
        selected={p.deleteStrategy}
        reason={p.deleteReason}
        onPick={p.onDelete}
      />
      <OptionGroup
        label="If a column's type changes"
        group="type-change"
        opts={p.options.type_change_policies}
        selected={p.typeChange}
        reason={() => null}
        onPick={p.onTypeChange}
      />
      <LineageFields chosen={p.lineage} onChange={p.onLineage} existing={p.existing} />
    </>
  )
}
