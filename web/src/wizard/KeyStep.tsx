import ColumnTable from '../components/ColumnTable'

interface Props {
  columns: Record<string, string>
  primaryKey: string[]
  // The key is the source's own, so it is shown and not editable.
  primaryKeyLocked: boolean
  onTogglePk: (col: string) => void
}

// The source table's columns, with the key every write dedups on ticked: a step of its own in the
// wizard, under the behavior options on the edit form, so the table has the form's whole width.
export default function KeyStep(p: Props) {
  return (
    <div className="key-field">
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
  )
}
