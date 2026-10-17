import { useEffect, useState } from 'react'

// The current time, refreshed every `intervalMs`, so text derived from it ("in 12m") doesn't go
// stale on a page that is left open.
export function useNow(intervalMs: number): Date {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), intervalMs)
    return () => clearInterval(id)
  }, [intervalMs])
  return now
}
