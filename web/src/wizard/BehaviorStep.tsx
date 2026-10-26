import type { CatalogOptions } from '../api/client'
import ColumnTable from '../components/ColumnTable'
import Select from '../components/Select'

interface EnumOpt {
  value: string
  description: string
}

interface Props {
  options: CatalogOptions
  readStrategy: string
  writeMode: string
  deleteStrategy: string
  cursorColumn: string
  // What the cursor can be: the source's choices, else every column.
  cursorColumns: string[]
  columns: Record<string, string>
  primaryKey: string[]
  // The key is the source's own, so it is shown and not editable.
  primaryKeyLocked: boolean
  readReason: (v: string) => string | null
  writeReason: (v: string) => string | null
  deleteReason: (v: string) => string | null
  onRead: (v: string) => void
  onWrite: (v: string) => void
  onDelete: (v: string) => void
  onCursor: (v: string) => void
  onTogglePk: (col: string) => void
  cdcPrerequisites?: string[]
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
        <span className="t mono">{opt.value}</span>
        <span className="d">{opt.description}</span>
      </span>
    </label>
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
  return (
    <>
      <div className="label">{label}</div>
      {available.map((o) => (
        <OptionCard key={o.value} opt={o} group={group} selected={selected} onPick={onPick} />
      ))}
      {available.length === 0 && <p className="muted small">No option here works with the choices above.</p>}
    </>
  )
}

export default function BehaviorStep(p: Props) {
  return (
    <div className="behavior-cols">
      <div>
        <OptionGroup
          label="Read strategy"
          group="read"
          opts={p.options.read_strategies}
          selected={p.readStrategy}
          reason={p.readReason}
          onPick={p.onRead}
        />
        {p.readStrategy === 'CDC' && p.cdcPrerequisites && p.cdcPrerequisites.length > 0 && (
          <div className="prereq-note" role="note">
            <span className="prereq-t">CDC needs, on the source:</span>
            <ul>
              {p.cdcPrerequisites.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>
        )}
        {p.readStrategy === 'INCREMENTAL' && (
          <label>
            <span>
              Cursor column <span className="req">Required</span>
            </span>
            <Select
              value={p.cursorColumn}
              placeholder="Select a column…"
              options={p.cursorColumns.map((c) => ({ value: c, label: c }))}
              onChange={p.onCursor}
            />
          </label>
        )}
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
      </div>
      <div className="behavior-right">
        <div className="label">
          Primary key — the dedup key <span className="req">Required</span>
        </div>
        {p.primaryKeyLocked && <p className="muted small">Primary key taken from the source's own key.</p>}
        <ColumnTable
          columns={p.columns}
          selectable
          locked={p.primaryKeyLocked}
          selected={p.primaryKey}
          onToggle={p.onTogglePk}
        />
      </div>
    </div>
  )
}
