import type { UniqueKey } from '../api/client'
import ColumnTable from '../components/ColumnTable'
import Notice from '../components/Notice'
import { SkeletonBlock } from '../components/Skeleton'
import { keyName, MERGE_WARNING, SAME_RUN_NOTE, unverifiedTitle, type UnverifiedKey } from '../lib/key'

// The keys a table declares, to choose the pipeline's from (#580): one of them, or columns of the
// user's own in their place, offered only to someone who may override a declared key.
export interface KeyChoice {
  declared: UniqueKey[]
  // The index of the declared key in use, or 'own' for columns ticked by hand.
  chosen: number | 'own'
  ownOffered: boolean
  onChoose: (choice: number | 'own') => void
}

// A key the source can't prove unique, and whether the user has accepted what that takes on.
export interface KeyWarning {
  kind: UnverifiedKey
  view: boolean
  accepted: boolean
  onAccept: (accepted: boolean) => void
}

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
  // Set for a table that declares more than one key, or one key that may be overridden.
  keyChoice?: KeyChoice
  keyWarning?: KeyWarning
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
  const choice = p.keyChoice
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
      {choice && names.length > 0 && (
        <fieldset className="option-group key-choice">
          <legend>
            <span className="field-name">Key to use</span>
          </legend>
          <div className="radio-row">
            {choice.declared.map((k, i) => (
              <label key={k.columns.join('\u0000')} className="radio-inline">
                <input
                  type="radio"
                  name="key-choice"
                  checked={choice.chosen === i}
                  onChange={() => choice.onChoose(i)}
                />
                <span>
                  {keyName(k)} <span className="mono muted">({k.columns.join(', ')})</span>
                </span>
              </label>
            ))}
            {choice.ownOffered && (
              <label className="radio-inline">
                <input
                  type="radio"
                  name="key-choice"
                  checked={choice.chosen === 'own'}
                  onChange={() => choice.onChoose('own')}
                />
                Other columns
              </label>
            )}
          </div>
        </fieldset>
      )}
      {p.primaryKeyLocked && !choice && (
        <p className="muted small">Primary key taken from the source's own key.</p>
      )}
      {p.primaryKeyLocked && choice && (
        <p className="muted small">
          The table declares this key, so every row has its own. The key boxes below show it.
        </p>
      )}
      {choice?.chosen === 'own' && <p className="muted small">Tick the columns that identify one row.</p>}
      {p.keyWarning && (
        <Notice tone="warn" title={unverifiedTitle(p.keyWarning.kind, p.keyWarning.view)}>
          <p>
            <strong>{MERGE_WARNING}</strong> {SAME_RUN_NOTE}
          </p>
          <label className="toggle-field">
            I accept this key. It is recorded with my name on the pipeline and in the audit log.
            <span className="switch">
              <input
                type="checkbox"
                role="switch"
                aria-label="Accept the unverified key"
                checked={p.keyWarning.accepted}
                onChange={(e) => p.keyWarning?.onAccept(e.target.checked)}
              />
              <span className="track" aria-hidden>
                <span className="knob" />
              </span>
            </span>
          </label>
        </Notice>
      )}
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
