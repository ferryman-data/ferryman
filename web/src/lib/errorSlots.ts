import { useCallback, useState } from 'react'

// One slot per request, so a request that succeeds clears only its own earlier failure. A
// page's requests used to share one error: a success cleared another request's failure.
export function useErrorSlots(): [
  string | null,
  (key: string, message: string | null) => void,
  Record<string, string | null>,
] {
  const [errors, setErrors] = useState<Record<string, string | null>>({})
  const setErrorFor = useCallback(
    (key: string, message: string | null) => setErrors((prev) => ({ ...prev, [key]: message })),
    [],
  )
  return [Object.values(errors).find((e) => e) ?? null, setErrorFor, errors]
}
