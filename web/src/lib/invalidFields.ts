import { useCallback, useState } from 'react'

// Tells a form that a field of its own shows something it hasn't applied, by the field's label.
export type OnInvalid = (label: string, invalid: boolean) => void

// The fields of a form that show a value they haven't applied: until each is corrected, a save would
// send the value held from before, which the form no longer shows. Gives what the disabled button
// says, and the callback the fields report to.
export function useInvalidFields(): [string | null, OnInvalid] {
  const [labels, setLabels] = useState<string[]>([])
  const report = useCallback<OnInvalid>((label, invalid) => {
    setLabels((now) => {
      if (now.includes(label) === invalid) return now
      return invalid ? [...now, label] : now.filter((l) => l !== label)
    })
  }, [])
  return [labels.length > 0 ? `Correct “${labels[0]}”: what it shows isn't applied.` : null, report]
}
