import type { CatalogOptions } from '../api/client'
import ColumnTable from '../components/ColumnTable'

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
  columns: Record<string, string>
  primaryKey: string[]
  readReason: (v: string) => string | null
  writeReason: (v: string) => string | null
  deleteReason: (v: string) => string | null
  onRead: (v: string) => void
  onWrite: (v: string) => void
  onDelete: (v: string) => void
  onCursor: (v: string) => void
  onTogglePk: (col: string) => void
}

function OptionCard({
  opt,
  selected,
  onPick,
  reason,
  group,
}: {
  opt: EnumOpt
  selected: string
  onPick: (v: string) => void
  reason: (v: string) => string | null
  group: string
}) {
  const why = reason(opt.value)
  const cls = why ? 'option-card disabled' : selected === opt.value ? 'option-card on' : 'option-card'
  return (
    <label className={cls}>
      <input
        type="radio"
        name={group}
        checked={selected === opt.value}
        disabled={Boolean(why)}
        onChange={() => onPick(opt.value)}
      />
      <span>
        <span className="t mono">{opt.value}</span>
        <span className="d">{opt.description}</span>
        {why && <span className="why">{why}</span>}
      </span>
    </label>
  )
}

export default function BehaviorStep(p: Props) {
  return (
    <div className="behavior-cols">
      <div>
        <div className="label">Read strategy</div>
        {p.options.read_strategies.map((o) => (
          <OptionCard
            key={o.value}
            opt={o}
            group="read"
            selected={p.readStrategy}
            onPick={p.onRead}
            reason={p.readReason}
          />
        ))}
        {p.readStrategy === 'INCREMENTAL' && (
          <label>
            Cursor column
            <select value={p.cursorColumn} onChange={(e) => p.onCursor(e.target.value)}>
              <option value="">Select a column…</option>
              {Object.keys(p.columns).map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </label>
        )}
        <div className="label">Write mode</div>
        {p.options.write_modes.map((o) => (
          <OptionCard
            key={o.value}
            opt={o}
            group="write"
            selected={p.writeMode}
            onPick={p.onWrite}
            reason={p.writeReason}
          />
        ))}
        <div className="label">Delete handling</div>
        {p.options.delete_strategies.map((o) => (
          <OptionCard
            key={o.value}
            opt={o}
            group="delete"
            selected={p.deleteStrategy}
            onPick={p.onDelete}
            reason={p.deleteReason}
          />
        ))}
      </div>
      <div className="behavior-right">
        <div className="label">Primary key — the dedup key</div>
        <ColumnTable columns={p.columns} selectable selected={p.primaryKey} onToggle={p.onTogglePk} />
      </div>
    </div>
  )
}
