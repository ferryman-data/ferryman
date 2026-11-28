import { useState, type ReactNode } from 'react'
import { api, type Job } from '../api/client'
import { useCanOn } from '../auth/permissions'
import { useToast } from '../toast/ToastContext'
import { PauseIcon, ResumeIcon, RunIcon } from './ActionIcons'
import ConfirmDialog from './ConfirmDialog'
import DeleteButton from './DeleteButton'
import Tooltip from './Tooltip'

interface Props {
  job: Job
  onChanged: () => void
  onDeleted?: () => void
  // On the job's own page: Run now is a named primary button at the end, after `children` (the
  // page's Edit), as on a pipeline's page. In a row every action stays an icon.
  labeled?: boolean
  children?: ReactNode
}

export default function JobActions({ job, onChanged, onDeleted, labeled, children }: Props) {
  const [busy, setBusy] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [modalError, setModalError] = useState<string | null>(null)
  const toast = useToast()
  const can = useCanOn(job)
  const canOperate = can('jobs:operate')
  const paused = job.status === 'PAUSED'
  const toggleLabel = paused ? 'Resume schedule' : 'Pause schedule'

  // "A run is already in progress" is the server's to say: mirrored into a disabled button here,
  // it would go stale.
  const act = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true)
    try {
      await fn()
      toast.success(`${job.name}: ${done}`)
      onChanged()
    } catch (err) {
      toast.error(`${job.name}: ${err instanceof Error ? err.message : 'Action failed'}`)
    } finally {
      setBusy(false)
    }
  }
  const run = () => void act(() => api.triggerJobRun(job.id), 'run started')

  const confirmDelete = async () => {
    setBusy(true)
    setModalError(null)
    try {
      await api.deleteJob(job.id)
      toast.success(`${job.name}: deleted`)
      setConfirming(false)
      ;(onDeleted ?? onChanged)()
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Delete failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div className="row-actions">
        {canOperate && (
          <>
            {!labeled && (
              <Tooltip text="Run now">
                <button
                  type="button"
                  className="btn-icon act-run"
                  disabled={busy}
                  aria-label={`Run ${job.name} now`}
                  onClick={run}
                >
                  <RunIcon />
                </button>
              </Tooltip>
            )}
            <Tooltip text={toggleLabel}>
              <button
                type="button"
                className={paused ? 'btn-icon act-resume' : 'btn-icon act-pause'}
                disabled={busy}
                aria-label={`${toggleLabel} for ${job.name}`}
                onClick={() =>
                  void act(
                    () => (paused ? api.resumeJob(job.id) : api.pauseJob(job.id)),
                    paused ? 'schedule resumed' : 'schedule paused',
                  )
                }
              >
                {paused ? <ResumeIcon /> : <PauseIcon />}
              </button>
            </Tooltip>
          </>
        )}
        {can('jobs:delete') && (
          <DeleteButton
            label={`Delete ${job.name}`}
            title="Delete job"
            disabled={busy}
            onClick={() => {
              setModalError(null)
              setConfirming(true)
            }}
          />
        )}
        {labeled && children}
        {labeled && canOperate && (
          <button type="button" className="btn" disabled={busy} onClick={run}>
            <RunIcon />
            Run now
          </button>
        )}
      </div>
      {confirming && (
        <ConfirmDialog
          title="Delete job"
          body={
            <>
              <strong>{job.name}</strong> and the history of its runs will be removed. Its pipelines stay,
              with their own runs, and no table is touched. This cannot be undone.
            </>
          }
          confirmLabel="Delete job"
          error={modalError}
          busy={busy}
          onConfirm={() => void confirmDelete()}
          onCancel={() => setConfirming(false)}
        />
      )}
    </>
  )
}
