import { useState, type ReactNode } from 'react'
import { api, type DataLoss, type Pipeline } from '../api/client'
import { useCan } from '../auth/permissions'
import { dataLossKey, dataLossText } from '../lib/dataLoss'
import { useToast } from '../toast/ToastContext'
import BusyLabel from './BusyLabel'

// The columns a destination holds less of than the source (#264), each with what it loses, under
// a line saying what the list is; anything the place needs (the wizard's switch) goes after.
export function DataLossList({
  title,
  losses,
  children,
}: {
  title: string
  losses: DataLoss[]
  children?: ReactNode
}) {
  return (
    <div className="data-loss-note" role="note">
      <span className="data-loss-t">{title}</span>
      <ul>
        {losses.map((loss) => (
          <li key={dataLossKey(loss)}>
            <span className="mono">{loss.column}</span>: {dataLossText(loss)}
          </li>
        ))}
      </ul>
      {children}
    </div>
  )
}

// On a pipeline's page: what the latest run found that nobody accepted, and a way to accept it,
// for whoever may edit the pipeline. The run wrote as it always has; accepting records who and when.
export function DataLossNotice({ pipeline, onChanged }: { pipeline: Pipeline; onChanged: () => void }) {
  const can = useCan()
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
    <DataLossList
      title="The latest run found columns the destination holds less of, which nobody has accepted:"
      losses={losses}
    >
      {can('pipelines:update') && (
        <div className="actions">
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => void accept()}>
            <BusyLabel busy={busy} doing="Accepting…">
              Accept data loss
            </BusyLabel>
          </button>
        </div>
      )}
    </DataLossList>
  )
}
