import { useDensity } from '../lib/density'
import { ChosenMark } from './ActionIcons'

// How tall every table's rows are, for the signed-in user: one toggle at the end of a list's
// filter row, pressed for compact rows and not for comfortable ones, and the same choice on every
// list.
export default function DensityToggle() {
  const { density, choose } = useDensity()
  const compact = density === 'compact'
  return (
    <div className="chip-presets density-toggle">
      <button
        type="button"
        className={compact ? 'preset on' : 'preset'}
        aria-pressed={compact}
        onClick={() => choose(compact ? 'comfortable' : 'compact')}
      >
        {compact && <ChosenMark />}
        Compact
      </button>
    </div>
  )
}
