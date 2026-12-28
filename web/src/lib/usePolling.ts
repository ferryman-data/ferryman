import { useEffect, useRef } from 'react'

export const POLL_INTERVAL_MS = 3000
// How long a poll that hasn't answered holds the next one back. Past it the answer is taken for
// lost, so one that never comes can't stop the page for good. Longer than nginx waits for the API
// (300 s, nginx.conf.template): sooner, and answers that are only slow would each be discarded.
export const POLL_LOST_AFTER_MS = 330_000

// Calls `refresh` every `intervalMs` while `enabled`, so a screen showing a queued or running
// run can follow it without a reload. Callers pass `enabled` only while something on screen is
// still in flight: polling stops by itself once everything has finished. A hidden tab doesn't
// poll, and refreshes once as soon as it is visible again. The latest `refresh` is always the
// one called, so callers can pass an inline function.
//
// `refresh` returns its request's promise, and the next poll waits for it: each request supersedes
// the one before it (lib/latest.ts), so polls sent faster than the API answers would each discard
// the last, and the page would show nothing new for as long as the API stayed slow.
export function usePolling(
  refresh: () => Promise<unknown> | void,
  enabled: boolean,
  intervalMs: number = POLL_INTERVAL_MS,
): void {
  const latest = useRef(refresh)
  useEffect(() => {
    latest.current = refresh
  })
  // The poll still unanswered, and when it was asked.
  const out = useRef<{ at: number } | null>(null)

  useEffect(() => {
    if (!enabled) return
    let timer: ReturnType<typeof setInterval> | null = null
    const ask = () => {
      const asked = latest.current()
      if (!asked) return
      const mine = { at: Date.now() }
      out.current = mine
      const answered = () => {
        if (out.current === mine) out.current = null
      }
      asked.then(answered, answered)
    }
    const poll = () => {
      if (out.current === null || Date.now() - out.current.at >= POLL_LOST_AFTER_MS) ask()
    }
    const start = () => {
      if (timer === null) timer = setInterval(poll, intervalMs)
    }
    const stop = () => {
      if (timer !== null) {
        clearInterval(timer)
        timer = null
      }
    }
    const onVisibility = () => {
      if (document.visibilityState === 'visible') {
        ask()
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
