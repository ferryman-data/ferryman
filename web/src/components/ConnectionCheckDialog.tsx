import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import type { ConnectionCheckResult } from '../api/client'
import { CheckIcon, CloseIcon } from './ActionIcons'
import ConfirmDialog from './ConfirmDialog'

// The check a connection gets before it is saved (#288): it connects as each of its roles and is
// asked what its credentials may do. The dialog runs the check and lists what was asked and how it
// came out. Nothing is saved while a check has failed; what could not be checked, and a warning (a
// right only some pipelines need), is said and leaves the save to the person. Once saved it stays, saying so over the checks, until it is
// closed: the checks that passed are there to be read. Read-only, it is what Test on the list shows.
interface Props {
  title: string
  // Asks the server for the check. Called when the dialog opens and on Check again.
  check: () => Promise<ConnectionCheckResult>
  // Read-only: only the checks, with a Close (the list's Test).
  readOnly?: boolean
  confirmLabel?: string
  danger?: boolean
  // The save the check stands before. A refusal's words stay in the dialog.
  onSave?: () => Promise<unknown>
  // False: a passed check waits for the button. Otherwise one with nothing failed and nothing left
  // unchecked saves at once: there is nothing for the person to decide.
  autoSave?: boolean
  // What saving will also do (the pipelines it restarts), shown under the checks. With one, the
  // button is always waited for.
  warning?: ReactNode
  // The saved dialog was closed: the form's own way on (back to the list).
  onSaved?: () => void
  onCancel: () => void
}

const OUTCOME = {
  passed: 'Passed',
  failed: 'Failed',
  not_checked: 'Not checked',
  warning: 'Warning',
} as const

export default function ConnectionCheckDialog({
  title,
  check,
  readOnly,
  confirmLabel = 'Save',
  danger = false,
  onSave,
  autoSave = true,
  warning,
  onSaved,
  onCancel,
}: Props) {
  const [result, setResult] = useState<ConnectionCheckResult | null>(null)
  const [checking, setChecking] = useState(true)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const alive = useRef(true)
  // The props as last rendered: a check that answers late saves with them, and the effect that
  // starts the first check runs once whatever is passed since.
  const latest = useRef({ check, onSave, autoSave, warning, readOnly })
  useEffect(() => {
    latest.current = { check, onSave, autoSave, warning, readOnly }
  })

  const save = useCallback(async () => {
    const { onSave } = latest.current
    if (!onSave) return
    setSaving(true)
    setError(null)
    try {
      await onSave()
      if (alive.current) setSaved(true)
    } catch (e) {
      if (alive.current) setError(e instanceof Error ? e.message : 'Failed to save connection')
    } finally {
      if (alive.current) setSaving(false)
    }
  }, [])

  // Only the check asked for last is acted on: Check again while one is out, or an effect run
  // twice (StrictMode), must not save twice.
  const asked = useRef(0)
  const run = useCallback(async () => {
    const mine = ++asked.current
    setChecking(true)
    setError(null)
    setResult(null)
    try {
      const answer = await latest.current.check()
      if (!alive.current || mine !== asked.current) return
      setResult(answer)
      const now = latest.current
      const decided = answer.ok && answer.checks.every((c) => c.outcome === 'passed')
      if (decided && now.autoSave && !now.warning && !now.readOnly) void save()
    } catch (e) {
      if (alive.current && mine === asked.current)
        setError(e instanceof Error ? e.message : 'The connection could not be checked')
    } finally {
      if (alive.current && mine === asked.current) setChecking(false)
    }
  }, [save])

  useEffect(() => {
    alive.current = true
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the check starts as the dialog opens
    void run()
    return () => {
      alive.current = false
    }
  }, [run])

  const failed = result !== null && !result.ok
  const body = (
    <>
      {/* Always here, so its words are announced when they change. */}
      <p className="muted small" role="status">
        {checking
          ? 'Checking the connection…'
          : result === null
            ? ''
            : failed
              ? 'A check failed.'
              : result.checks.some((c) => c.outcome === 'warning')
                ? saved
                  ? 'The connection is saved, with a warning.'
                  : readOnly
                    ? 'Nothing failed. There is a warning.'
                    : 'Nothing failed. Read the warning before you save.'
                : result.checks.some((c) => c.outcome === 'not_checked')
                  ? saved
                    ? 'The connection is saved. Some of it could not be checked.'
                    : 'Nothing failed. Some of it could not be checked.'
                  : saved
                    ? 'Every check passed. The connection is saved.'
                    : 'Every check passed.'}
      </p>
      {result && (
        <ul className="check-list" aria-label="Checks">
          {result.checks.map((c, i) => (
            <li key={i} className={`check ${c.outcome}`}>
              {c.outcome === 'passed' ? (
                <CheckIcon />
              ) : c.outcome === 'failed' ? (
                <CloseIcon />
              ) : (
                <span className="check-none" />
              )}
              <span className="check-body">
                <span>
                  <span className="muted small">As a {c.role}</span> {c.check}{' '}
                  <span className="check-outcome">{OUTCOME[c.outcome]}</span>
                </span>
                {c.detail && <span className="muted small">{c.detail}</span>}
                {c.fix && <code>{c.fix}</code>}
              </span>
            </li>
          ))}
        </ul>
      )}
      {!checking && !saved && (
        <button type="button" className="link" disabled={saving} onClick={() => void run()}>
          Check again
        </button>
      )}
      {!failed && !saved && warning}
    </>
  )

  // Saved: nothing left to decide, so one Close, which is the way on. A dialog of its own (the
  // key): the button that saved is gone, and a new dialog takes the focus and traps Tab afresh.
  if (saved)
    return (
      <ConfirmDialog key="saved" title="Connection saved" info onCancel={() => onSaved?.()}>
        {body}
      </ConfirmDialog>
    )
  if (readOnly)
    return (
      <ConfirmDialog title={title} info error={error} onCancel={onCancel}>
        {body}
      </ConfirmDialog>
    )
  return (
    <ConfirmDialog
      title={title}
      confirmLabel={confirmLabel}
      danger={danger}
      busy={saving}
      error={error}
      canConfirm={!checking && result !== null && result.ok}
      why={
        checking
          ? 'Checking the connection…'
          : failed
            ? 'Nothing is saved until every check passes. Correct it, then check again.'
            : result === null
              ? 'The connection has not been checked.'
              : null
      }
      onConfirm={() => void save()}
      onCancel={onCancel}
    >
      {body}
    </ConfirmDialog>
  )
}
