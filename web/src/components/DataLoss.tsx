import { useState, type ReactNode } from 'react'
import { api, type DataLoss, type Pipeline } from '../api/client'
import { useCanOn } from '../auth/permissions'
import { KEY_LOSS_TEXT, STOPPED_TEXT, columnsText, dataLossKey, dataLossShort } from '../lib/dataLoss'
import { useToast } from '../toast/ToastContext'
import BusyLabel from './BusyLabel'
import Notice from './Notice'

// The columns a destination holds less of than the source (#264): one row each (the column, its
// types, what it loses, Key when it is in the key), and once, under them, what a key column's loss
// can do.
export function DataLossRows({ losses }: { losses: DataLoss[] }) {
  return (
    <>
      <table className="loss-table">
        <thead className="visually-hidden">
          <tr>
            <th scope="col">Column</th>
            <th scope="col">Source type to destination type</th>
            <th scope="col">Lost</th>
            <th scope="col">In the key</th>
          </tr>
        </thead>
        <tbody>
          {losses.map((loss) => (
            <tr key={dataLossKey(loss)}>
              <td className="mono">{loss.column}</td>
              <td className="mono loss-types">
                {loss.from} → {loss.to}
              </td>
              <td>{dataLossShort(loss)}</td>
              <td>{loss.key && <span className="tag word accent">Key</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {losses.some((loss) => loss.key) && <p className="notice-foot">{KEY_LOSS_TEXT}</p>}
    </>
  )
}

// The switch that accepts the losses listed above it, in a wizard's review and the edit form.
export function DataLossAccept({
  accepted,
  onAccept,
}: {
  accepted: boolean
  onAccept: (yes: boolean) => void
}) {
  return (
    <label className="toggle-field">
      I accept this data loss. It is recorded with my name in the audit log.
      <span className="switch">
        <input
          type="checkbox"
          role="switch"
          aria-label="Accept the data loss"
          checked={accepted}
          onChange={(e) => onAccept(e.target.checked)}
        />
        <span className="track" aria-hidden>
          <span className="knob" />
        </span>
      </span>
    </label>
  )
}

// The wizard's and the edit form's: what the destination will lose, and the switch that accepts it.
export function DataLossReview({ losses, children }: { losses: DataLoss[]; children: ReactNode }) {
  return (
    <Notice tone="warn" title={`${columnsText(losses.length)} will lose data at the destination`}>
      <DataLossRows losses={losses} />
      {children}
    </Notice>
  )
}

// The wizard of several tables': each table's columns under its name, and one switch for all.
export function DataLossByTable({
  tables,
  children,
}: {
  tables: { table: string; losses: DataLoss[] }[]
  children: ReactNode
}) {
  const total = tables.reduce((n, t) => n + t.losses.length, 0)
  return (
    <Notice
      tone="warn"
      title={`${columnsText(total)} in ${tables.length.toLocaleString('en-US')} ${tables.length === 1 ? 'table' : 'tables'} will lose data at the destination`}
    >
      {tables.map((t) => (
        <section key={t.table}>
          <h3 className="label">{t.table}</h3>
          <DataLossRows losses={t.losses} />
        </section>
      ))}
      {children}
    </Notice>
  )
}

// On a pipeline's page: what a run found that nobody accepted, and a way to accept it, for
// whoever may edit the pipeline. Runs stop on it before they write; accepting records who and
// when, and the next run writes. It never says the latest run stopped: one from before runs
// stopped recorded its loss and succeeded.
export function DataLossNotice({ pipeline, onChanged }: { pipeline: Pipeline; onChanged: () => void }) {
  const can = useCanOn(pipeline)
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const losses = pipeline.data_loss_unacknowledged
  if (losses.length === 0) return null

  const accept = async () => {
    setBusy(true)
    try {
      await api.acknowledgeDataLoss(pipeline.id, losses)
      toast.success(`${pipeline.name}: data loss accepted`)
      onChanged()
    } catch (e) {
      toast.error(`${pipeline.name}: ${e instanceof Error ? e.message : 'Could not accept the data loss'}`)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Notice
      tone="warn"
      title={`${columnsText(losses.length)} would lose data at the destination`}
      action={
        can('pipelines:update') && (
          <button type="button" className="btn-ghost" disabled={busy} onClick={() => void accept()}>
            <BusyLabel busy={busy} doing="Accepting…">
              Accept data loss
            </BusyLabel>
          </button>
        )
      }
    >
      <DataLossRows losses={losses} />
      <p className="notice-foot">{STOPPED_TEXT}</p>
    </Notice>
  )
}
