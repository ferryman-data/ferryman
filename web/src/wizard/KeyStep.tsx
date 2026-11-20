import ColumnTable from '../components/ColumnTable'
import { SkeletonBlock } from '../components/Skeleton'

interface Props {
  // Whether the columns have been read: an empty table of them is loading, a failure or a table
  // with nothing to read, and the step says which.
  // The wizard's; the edit form reads its columns before it shows this.
  state?: 'none' | 'loading' | 'loaded' | 'failed'
  onRetry?: () => void
  columns: Record<string, string>
  primaryKey: string[]
  // The key is the source's own, so it is shown and not editable.
  primaryKeyLocked: boolean
  onTogglePk: (col: string) => void
  // The columns the pipeline copies (#210); those in copyLocked (its key and cursor) always are.
  // Left unset where nothing can be left out (Blob Storage's payload mode).
  copied?: string[]
  copyLocked: string[]
  onToggleCopy: (col: string) => void
  // Every column, any the source adds later too, rather than a list of its own: a saved list can
  // hold every column the source has now and still leave a later one out.
  everyColumn: boolean
}

// The source table's columns, with the key every write dedups on ticked and the columns copied: a
// step of its own in the wizard, under the behavior options on the edit form, so the table has the
// form's whole width.
export default function KeyStep(p: Props) {
  const names = Object.keys(p.columns)
  return (
    <div className="key-field">
      <div className="label">
        Primary key — the dedup key<span aria-hidden="true"> *</span>
        {/* No one box can take `required`: any column may be the key, and not every one must be. */}
        <span className="visually-hidden"> (required)</span>
      </div>
      {p.state === 'loading' && (
        <div role="status">
          <SkeletonBlock lines={4} label="Loading columns…" />
        </div>
      )}
      {p.state === 'failed' && (
        <p className="muted">
          The columns could not be read.{' '}
          <button type="button" className="link" onClick={p.onRetry}>
            Try again
          </button>
        </p>
      )}
      {p.state === 'loaded' && names.length === 0 && (
        <p className="muted">
          Nothing to read here: no columns were found. Go back to Route and check the table and how it is
          read.
        </p>
      )}
      {p.primaryKeyLocked && <p className="muted small">Primary key taken from the source's own key.</p>}
      {names.length > 0 && p.copied && (
        <p className="muted small" role="status">
          {p.everyColumn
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
