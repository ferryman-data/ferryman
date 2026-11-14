import { useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'
import { DEFAULT_PAGE_SIZE, PAGE_SIZES } from './pagination'

// A list's filters and paging live in the address (#285), so Back from a run's pipeline returns
// to the filtered page it left, and a filtered view can be bookmarked or sent to someone. Held
// in state, both were gone on return.
//
// `page` and `size` are the paging; every other key is a filter of the page's own. A default is
// never written (page 1, the default size, an empty filter), so the plain address stays the
// plain list. A change replaces the history entry: Back leaves the list, it doesn't step through
// every filter tried.
const LARGEST_PAGE_SIZE = Math.max(...PAGE_SIZES)

export function useListParams() {
  const [params, setParams] = useSearchParams()

  const set = useCallback(
    (changes: Record<string, string | number | null>) =>
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          for (const [key, value] of Object.entries(changes)) {
            const unset =
              value === null ||
              value === '' ||
              (key === 'page' && value === 1) ||
              (key === 'size' && value === DEFAULT_PAGE_SIZE)
            if (unset) next.delete(key)
            else next.set(key, String(value))
          }
          return next
        },
        { replace: true },
      ),
    [setParams],
  )

  // Only a whole number from 1 names a page, and only an offered size a size: anything else in
  // an address typed or pasted is the default.
  // A row of digits is not yet a page: past what a number holds exactly, the offset made from
  // it is written "1e+22", which the API refuses, and the list failed to load.
  const typed = /^[1-9]\d*$/.test(params.get('page') ?? '') ? Number(params.get('page')) : 1
  const page = Number.isSafeInteger(typed * LARGEST_PAGE_SIZE) ? typed : 1
  const size = Number(params.get('size'))
  const pageSize = PAGE_SIZES.includes(size) ? size : DEFAULT_PAGE_SIZE
  const get = useCallback((key: string) => params.get(key) ?? '', [params])

  return { page, pageSize, get, set }
}
