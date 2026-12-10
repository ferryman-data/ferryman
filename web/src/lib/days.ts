// A day picked in the viewer's own zone as the instant it starts, for a date range (the audit
// log's, a list of runs'): "to" is sent as the start of the day after, since a range's end is
// exclusive.
export function dayStart(day: string, plusDays = 0): string | undefined {
  const [y, m, d] = day.split('-').map(Number)
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return undefined
  const at = new Date(y, m - 1, d + plusDays)
  return Number.isNaN(at.getTime()) ? undefined : at.toISOString()
}

// A day as an address holds it, or none: anything else typed or pasted there is no filter.
export const aDay = (text: string): string => (dayStart(text) === undefined ? '' : text)
