// Whether the viewer's own settings show a 12-hour clock. Dates are worded in US English like
// the rest of the interface, but which clock someone reads is not a matter of language: a
// 24-hour reader shown "9:46 PM" has to convert every time. Worked out once: it can't change
// while the page is open.
const twelveHour = new Intl.DateTimeFormat(undefined, { hour: 'numeric' }).resolvedOptions().hour12 ?? true

// Spread into the options of every time the app formats.
export const VIEWER_CLOCK: { hour12: boolean } = { hour12: twelveHour }
