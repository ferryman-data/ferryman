// The test button's icon, and the spinner it shows while a test runs (connections, cloud
// credentials).
export const TestIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M3 12h4l3-7 4 14 3-7h4" />
  </svg>
)

// Dasharray leaves a gap so the rotation is visible on a plain circle.
export const SpinnerIcon = () => (
  <svg viewBox="0 0 24 24" className="spinner" aria-hidden="true">
    <circle cx="12" cy="12" r="8.5" strokeDasharray="40 18" />
  </svg>
)
