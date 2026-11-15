import { useEffect, useState } from 'react'

// A number that changes each time an animation ends or is canceled anywhere on the page while
// `active`. What
// is placed from another element's box (a list under its control, a tooltip by its button)
// measures again when it changes: an arrival that scales or moves its contents (a dialog
// settling, a row growing open, a list dropping in) leaves a box measured mid-way a few pixels
// off, for good.
export function useSettled(active: boolean): number {
  const [settled, setSettled] = useState(0)
  useEffect(() => {
    if (!active) return
    const onEnd = () => setSettled((n) => n + 1)
    // Canceled too: switching reduced motion on while something arrives removes its animation
    // and snaps it into place, and that ends with `animationcancel`, never `animationend`.
    document.addEventListener('animationend', onEnd, true)
    document.addEventListener('animationcancel', onEnd, true)
    return () => {
      document.removeEventListener('animationend', onEnd, true)
      document.removeEventListener('animationcancel', onEnd, true)
    }
  }, [active])
  return settled
}
