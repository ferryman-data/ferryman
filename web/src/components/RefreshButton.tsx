import { useEffect, useRef, useState } from 'react'
import { RefreshIcon } from './ActionIcons'
import { SpinnerIcon } from './TestIcons'
import Tooltip from './Tooltip'

const REDUCED = '(prefers-reduced-motion: reduce)'
// Whether the arrow may turn: not with reduced motion, and not where nothing is drawn (jsdom),
// where a turn would never end.
const moves = () => typeof matchMedia === 'function' && !matchMedia(REDUCED).matches

// Stands after a list card's title, at the start of its filter row: reads the list again, as it is
// filtered and paged. A press turns its arrow once round, the way it points, so a read that
// answers at once still shows it was asked for. Busy, like the test button, until the list's own
// request has answered (the spinner, once the turn is over); a failure shows in the list's error
// slot, as a load's does.
export default function RefreshButton({
  what,
  onRefresh,
}: {
  what: string
  // A read that answers later returns its promise; one that only starts a read returns nothing.
  onRefresh: () => Promise<unknown> | void
}) {
  const [busy, setBusy] = useState(false)
  // The presses that turned the arrow, which keys each turn so a second press starts it again, and
  // whether a turn is still going.
  const [turns, setTurns] = useState(0)
  const [turning, setTurning] = useState(false)
  const arrow = useRef<HTMLSpanElement>(null)
  // The turn is over when its animation ends, or is called off (the button hidden mid-turn), which
  // ends with `animationcancel` and never `animationend`.
  useEffect(() => {
    const el = arrow.current
    if (!el) return
    const over = () => setTurning(false)
    el.addEventListener('animationend', over)
    el.addEventListener('animationcancel', over)
    return () => {
      el.removeEventListener('animationend', over)
      el.removeEventListener('animationcancel', over)
    }
  }, [turns])
  const refresh = () => {
    if (moves()) {
      setTurns((n) => n + 1)
      setTurning(true)
    }
    const asked = onRefresh()
    if (!asked) return
    setBusy(true)
    void asked.finally(() => setBusy(false))
  }
  return (
    <Tooltip text={busy ? 'Refreshing…' : 'Refresh'}>
      <button
        type="button"
        className={busy ? 'btn-icon list-refresh busy' : 'btn-icon list-refresh'}
        disabled={busy}
        aria-busy={busy}
        aria-label={`Refresh ${what}`}
        onClick={refresh}
      >
        {turning ? (
          <span key={turns} ref={arrow} className="refresh-turn">
            <RefreshIcon />
          </span>
        ) : busy ? (
          <SpinnerIcon />
        ) : (
          <RefreshIcon />
        )}
      </button>
    </Tooltip>
  )
}
