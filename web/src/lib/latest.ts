import { useCallback, useRef } from 'react'

// Each request takes a ticket; only the newest ticket may update state. A slower response
// to a superseded request (a page or filter the user has left, a source they switched
// away from) used to overwrite the newer one.
export function useLatestRequest(): () => () => boolean {
  const latest = useRef(0)
  return useCallback(() => {
    const ticket = ++latest.current
    return () => ticket === latest.current
  }, [])
}
