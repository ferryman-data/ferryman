import { useEffect, useRef } from 'react'

export const POLL_INTERVAL_MS = 3000

// Calls `refresh` every `intervalMs` while `enabled`, so a screen showing a queued or running
// run can follow it without a reload. Callers pass `enabled` only while something on screen is
// still in flight: polling stops by itself once everything has finished. A hidden tab doesn't
// poll, and refreshes once as soon as it is visible again. The latest `refresh` is always the
// one called, so callers can pass an inline function.
export function usePolling(
  refresh: () => void,
  enabled: boolean,
  intervalMs: number = POLL_INTERVAL_MS,
): void {
  const latest = useRef(refresh)
  useEffect(() => {
    latest.current = refresh
  })

  useEffect(() => {
    if (!enabled) return
    let timer: ReturnType<typeof setInterval> | null = null
    const start = () => {
      if (timer === null) timer = setInterval(() => latest.current(), intervalMs)
    }
    const stop = () => {
      if (timer !== null) {
        clearInterval(timer)
        timer = null
      }
    }
    const onVisibility = () => {
      if (document.visibilityState === 'visible') {
        latest.current()
        start()
      } else {
        stop()
      }
    }
    if (document.visibilityState === 'visible') start()
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      stop()
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [enabled, intervalMs])
}
