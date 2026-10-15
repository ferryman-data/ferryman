import { STAGES, statusLabel } from '../lib/runs'

// Where a run in flight is: one segment per stage, the current one lit. There is no
// percentage: the total number of rows isn't known until extraction ends. Renders nothing
// for a run that isn't in flight.
export default function StageProgress({ status }: { status: string }) {
  const at = STAGES.indexOf(status)
  if (at === -1) return null
  return (
    <span
      className="stage-progress"
      role="progressbar"
      aria-valuemin={1}
      aria-valuemax={STAGES.length}
      aria-valuenow={at + 1}
      aria-valuetext={`${statusLabel(status)}, step ${at + 1} of ${STAGES.length}`}
    >
      {STAGES.map((stage, i) => (
        <span key={stage} className={i < at ? 'stage-seg done' : i === at ? 'stage-seg on' : 'stage-seg'} />
      ))}
    </span>
  )
}
