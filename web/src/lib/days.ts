// A day picked in the viewer's own zone as the instant it starts, for a date range (the audit
// log's, a list of runs'): "to" is sent as the start of the day after, since a range's end is
// exclusive.
export function dayStart(day: string, plusDays = 0): string | undefined {
  const [y, m, d] = day.split('-').map(Number)
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return undefined
  // Date takes February 31 as March 3: a day the calendar lacks is no day.
  const day0 = new Date(y, m - 1, d)
  if (day0.getFullYear() !== y || day0.getMonth() !== m - 1 || day0.getDate() !== d) return undefined
  return new Date(y, m - 1, d + plusDays).toISOString()
}

// A day as an address holds it, or none: anything else typed or pasted there is no filter.
export const aDay = (text: string): string => (dayStart(text) === undefined ? '' : text)
