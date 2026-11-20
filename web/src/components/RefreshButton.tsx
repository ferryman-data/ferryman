import { useState } from 'react'
import { RefreshIcon } from './ActionIcons'
import { SpinnerIcon } from './TestIcons'
import Tooltip from './Tooltip'

// Ends a list card's filter row: reads the list again, as it is filtered and paged. Busy, like the
// test button, until the list's own request has answered; a failure shows in the list's error
// slot, as a load's does.
export default function RefreshButton({
  what,
  onRefresh,
}: {
  what: string
  onRefresh: () => Promise<unknown>
}) {
  const [busy, setBusy] = useState(false)
  const refresh = () => {
    setBusy(true)
    void onRefresh().finally(() => setBusy(false))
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
        {busy ? <SpinnerIcon /> : <RefreshIcon />}
      </button>
    </Tooltip>
  )
}
