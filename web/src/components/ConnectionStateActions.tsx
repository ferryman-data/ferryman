import { useState } from 'react'
import { api, type Connection } from '../api/client'
import { useToast } from '../toast/ToastContext'
import { DisableIcon, EnableIcon, PauseIcon, ResumeIcon } from './ActionIcons'
import ConfirmDialog from './ConfirmDialog'
import Tooltip from './Tooltip'

// Pause or resume, disable or enable a connection (#484), for whoever may edit it: on its row in
// the list and on its own page. Each is confirmed first, with what it stops or starts. A disabled
// connection is enabled, never paused or resumed.
type StateAction = 'pause' | 'resume' | 'disable' | 'enable'

const STATE_ACTIONS: Record<StateAction, { title: string; done: string }> = {
  pause: { title: 'Pause connection', done: 'paused' },
  resume: { title: 'Resume connection', done: 'resumed' },
  disable: { title: 'Disable connection', done: 'disabled' },
  enable: { title: 'Enable connection', done: 'enabled' },
}

// What a change of a connection's state does, said before it is made (#484). Its pipelines keep
// their own status throughout: one paused or disabled itself stays so when the connection is back.
function stateBody(c: Connection, action: StateAction) {
  const using =
    c.pipelines == null
      ? null
      : c.pipelines.length === 1
        ? '1 pipeline uses it.'
        : `${c.pipelines.length.toLocaleString('en-US')} pipelines use it.`
  if (action === 'pause' || action === 'disable')
    return (
      <>
        Nothing will run through <strong>{c.name}</strong> until it is{' '}
        {action === 'pause' ? 'resumed' : 'enabled'}
        {action === 'disable' && ', and no pipeline can be created on it'}. Runs in progress finish, and
        queued runs wait. {using}
      </>
    )
  return (
    <>
      Runs go through <strong>{c.name}</strong> again. Pipelines that are due are queued at once
      {c.max_concurrent_runs != null
        ? `, and start at most ${c.max_concurrent_runs.toLocaleString('en-US')} at a time`
        : ''}
      . A pipeline that was paused or disabled itself stays as it is. {using}
    </>
  )
}

export default function ConnectionStateActions({
  connection: c,
  onChanged,
}: {
  connection: Connection
  onChanged: (changed: Connection) => void
}) {
  const [pending, setPending] = useState<StateAction | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const toast = useToast()

  const ask = (action: StateAction) => {
    setError(null)
    setPending(action)
  }

  const change = async (action: StateAction) => {
    setBusy(true)
    setError(null)
    try {
      const changed = await api.setConnectionStatus(c.id, action)
      toast.success(`${c.name}: ${STATE_ACTIONS[action].done}`)
      setPending(null)
      onChanged(changed)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const paused = c.status === 'PAUSED'
  const disabled = c.status === 'DISABLED'
  return (
    <>
      {!disabled && (
        <Tooltip text={paused ? 'Resume connection' : 'Pause connection'}>
          <button
            type="button"
            className={paused ? 'btn-icon act-resume' : 'btn-icon act-pause'}
            aria-label={`${paused ? 'Resume' : 'Pause'} ${c.name}`}
            onClick={() => ask(paused ? 'resume' : 'pause')}
          >
            {paused ? <ResumeIcon /> : <PauseIcon />}
          </button>
        </Tooltip>
      )}
      <Tooltip text={disabled ? 'Enable connection' : 'Disable connection'}>
        <button
          type="button"
          className={disabled ? 'btn-icon act-enable' : 'btn-icon act-disable'}
          aria-label={`${disabled ? 'Enable' : 'Disable'} ${c.name}`}
          onClick={() => ask(disabled ? 'enable' : 'disable')}
        >
          {disabled ? <EnableIcon /> : <DisableIcon />}
        </button>
      </Tooltip>
      {pending && (
        <ConfirmDialog
          title={STATE_ACTIONS[pending].title}
          body={stateBody(c, pending)}
          confirmLabel={STATE_ACTIONS[pending].title}
          danger={pending === 'pause' || pending === 'disable'}
          busy={busy}
          error={error}
          onConfirm={() => void change(pending)}
          onCancel={() => setPending(null)}
        />
      )}
    </>
  )
}
