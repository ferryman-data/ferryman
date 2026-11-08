import ColumnTable from '../components/ColumnTable'

interface Props {
  columns: Record<string, string>
  primaryKey: string[]
  // The key is the source's own, so it is shown and not editable.
  primaryKeyLocked: boolean
  onTogglePk: (col: string) => void
  // The columns the pipeline copies (#210); those in copyLocked (its key and cursor) always are.
  copied: string[]
  copyLocked: string[]
  onToggleCopy: (col: string) => void
}

// The source table's columns, with the key every write dedups on ticked and the columns copied: a
// step of its own in the wizard, under the behavior options on the edit form, so the table has the
// form's whole width.
export default function KeyStep(p: Props) {
  const names = Object.keys(p.columns)
  const leftOut = names.length - p.copied.length
  return (
    <div className="key-field">
      <div className="label">
        Primary key — the dedup key <span className="req">Required</span>
      </div>
      {p.primaryKeyLocked && <p className="muted small">Primary key taken from the source's own key.</p>}
      {names.length > 0 && (
        <p className="muted small" role="status">
          {leftOut === 0
            ? 'Every column is copied, and any the source adds later. Untick a column to leave it out.'
            : `${p.copied.length} of ${names.length} columns are copied; one the source adds later isn't. The key and the cursor are always copied.`}
        </p>
      )}
      <ColumnTable
        columns={p.columns}
        selectable
        locked={p.primaryKeyLocked}
        selected={p.primaryKey}
        onToggle={p.onTogglePk}
        copied={p.copied}
        copyLocked={p.copyLocked}
        onToggleCopy={p.onToggleCopy}
      />
    </div>
  )
}
