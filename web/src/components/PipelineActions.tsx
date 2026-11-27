import { useState, type ReactNode } from 'react'
import { api, type Pipeline } from '../api/client'
import { useToast } from '../toast/ToastContext'
import { DisableIcon, EnableIcon, PauseIcon, ResumeIcon } from './ActionIcons'
import DeleteButton from './DeleteButton'
import Tooltip from './Tooltip'
import ConfirmDialog from './ConfirmDialog'
import { useCanOn } from '../auth/permissions'
import { writesToText } from '../lib/target'

interface Props {
  pipeline: Pipeline
  onChanged: () => void
  onDeleted?: () => void
  // On the pipeline's own page, whose heading has room for words: Run now is a named primary
  // button at the end, after `children` (the page's Edit). In a row every action stays an icon.
  labeled?: boolean
  children?: ReactNode
}

// Run is a circled triangle so it stays distinct from the bare triangle used to
// resume a schedule — otherwise a paused pipeline shows two identical glyphs.
const RunIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <circle cx="12" cy="12" r="9" />
    <path d="M10 8.5 16 12l-6 3.5z" fill="currentColor" stroke="none" />
  </svg>
)

export default function PipelineActions({ pipeline, onChanged, onDeleted, labeled, children }: Props) {
  const [busy, setBusy] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [dropTable, setDropTable] = useState(false)
  const [modalError, setModalError] = useState<string | null>(null)
  const toast = useToast()
  const can = useCanOn(pipeline)
  const canOperate = can('pipelines:operate')
  const canDelete = can('pipelines:delete')
  const paused = pipeline.status === 'PAUSED'
  const disabled = pipeline.status === 'DISABLED'
  const toggleLabel = paused ? 'Resume schedule' : 'Pause schedule'
  // Disabled is a hard stop, so state the rule in the UI rather than letting the
  // user click into the server's 409.
  const blocked = disabled ? 'Pipeline is disabled' : undefined
  // A run, by hand too, needs both its connections active (#484). Its own schedule is still its
  // own to pause or resume.
  const held = pipeline.held_by
  const runBlocked =
    blocked ??
    (held ? `${held.connection_name} is ${held.state.toLowerCase()}: nothing runs through it` : undefined)

  // The server is the single guard for "a run is already in progress" — that state is
  // live and would go stale if mirrored into a disabled button here.
  const act = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true)
    try {
      await fn()
      toast.success(`${pipeline.name}: ${done}`)
      onChanged()
    } catch (err) {
      toast.error(`${pipeline.name}: ${err instanceof Error ? err.message : 'Action failed'}`)
    } finally {
      setBusy(false)
    }
  }

  const run = () => void act(() => api.triggerRun(pipeline.id), 'run queued')

  const runNow = (
    <button type="button" className="btn" disabled={busy} onClick={run}>
      <RunIcon />
      Run now
    </button>
  )

  const confirmDelete = async () => {
    setBusy(true)
    setModalError(null)
    try {
      const res = await api.deletePipeline(pipeline.id, dropTable)
      // Deleted either way: what it couldn't clean up after it stays on screen, as a save's does.
      toast.success(`${pipeline.name}: deleted`)
      const warnings = res?.warnings ?? []
      if (warnings.length > 0) toast.error(`${pipeline.name}: ${warnings.join(' ')}`)
      setConfirming(false)
      ;(onDeleted ?? onChanged)()
    } catch (err) {
      setModalError(err instanceof Error ? err.message : 'Delete failed')
    } finally {
      setBusy(false)
    }
  }

  // What a dropped table is: the destination's schema.table (server's writes_to), typed to confirm.
  // The pipeline's name can hold characters that are hard to type, and the source stream is not
  // the table that gets dropped when the pipeline writes under another name.
  const dropTarget = pipeline.writes_to ? writesToText(pipeline.writes_to) : pipeline.stream

  return (
    <>
      <div className="row-actions">
        {canOperate && (
          <>
            {!labeled && (
              <Tooltip text="Run now" reason={runBlocked}>
                <button
                  type="button"
                  className="btn-icon act-run"
                  disabled={busy}
                  aria-label={`Run ${pipeline.name} now`}
                  onClick={run}
                >
                  <RunIcon />
                </button>
              </Tooltip>
            )}
            <Tooltip text={toggleLabel} reason={blocked}>
              <button
                type="button"
                className={paused ? 'btn-icon act-resume' : 'btn-icon act-pause'}
                disabled={busy}
                aria-label={`${toggleLabel} for ${pipeline.name}`}
                onClick={() =>
                  void act(
                    () => (paused ? api.resumePipeline(pipeline.id) : api.pausePipeline(pipeline.id)),
                    paused ? 'schedule resumed' : 'schedule paused',
                  )
                }
              >
                {paused ? <ResumeIcon /> : <PauseIcon />}
              </button>
            </Tooltip>
            <Tooltip text={disabled ? 'Enable pipeline' : 'Disable pipeline'}>
              <button
                type="button"
                className={disabled ? 'btn-icon act-enable' : 'btn-icon act-disable'}
                disabled={busy}
                aria-label={`${disabled ? 'Enable' : 'Disable'} ${pipeline.name}`}
                onClick={() =>
                  void act(
                    () => (disabled ? api.enablePipeline(pipeline.id) : api.disablePipeline(pipeline.id)),
                    disabled ? 'pipeline enabled' : 'pipeline disabled',
                  )
                }
              >
                {disabled ? <EnableIcon /> : <DisableIcon />}
              </button>
            </Tooltip>
          </>
        )}
        {canDelete && (
          <DeleteButton
            label={`Delete ${pipeline.name}`}
            title="Delete pipeline"
            disabled={busy}
            onClick={() => {
              setDropTable(false)
              setModalError(null)
              setConfirming(true)
            }}
          />
        )}
        {labeled && children}
        {labeled &&
          canOperate &&
          // Its name is on it, so it takes a tooltip only to say why it can't run.
          (runBlocked ? (
            <Tooltip text="Run now" reason={runBlocked}>
              {runNow}
            </Tooltip>
          ) : (
            runNow
          ))}
      </div>
      {confirming && (
        <ConfirmDialog
          title="Delete pipeline"
          body={
            <>
              <strong>{pipeline.name}</strong> and its entire run history will be removed. This cannot be
              undone.
            </>
          }
          requireTyped={dropTable ? dropTarget : undefined}
          error={modalError}
          busy={busy}
          onConfirm={() => void confirmDelete()}
          onCancel={() => setConfirming(false)}
        >
          <label className="toggle-field">
            Also drop the destination table ({dropTarget})
            <span className="switch">
              <input
                type="checkbox"
                role="switch"
                aria-label="Also drop the destination table"
                checked={dropTable}
                onChange={(e) => setDropTable(e.target.checked)}
              />
              <span className="track" aria-hidden>
                <span className="knob" />
              </span>
            </span>
          </label>
          {dropTable && (
            <p className="warn-line">
              The table and all rows in it are destroyed. Ferryman may not have created this table.
            </p>
          )}
        </ConfirmDialog>
      )}
    </>
  )
}
