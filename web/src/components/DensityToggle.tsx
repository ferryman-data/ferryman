import { useDensity, type Density } from '../lib/density'
import { ChosenMark } from './ActionIcons'

const CHOICES: { value: Density; label: string }[] = [
  { value: 'comfortable', label: 'Comfortable' },
  { value: 'compact', label: 'Compact' },
]

// How tall every table's rows are, for the signed-in user: at the end of a list's filter row, and
// the same choice on every list.
export default function DensityToggle() {
  const { density, choose } = useDensity()
  return (
    <div className="chip-presets density-toggle" role="group" aria-label="Row density">
      {CHOICES.map((c) => (
        <button
          key={c.value}
          type="button"
          className={density === c.value ? 'preset on' : 'preset'}
          aria-pressed={density === c.value}
          onClick={() => choose(c.value)}
        >
          {density === c.value && <ChosenMark />}
          {c.label}
        </button>
      ))}
    </div>
  )
}
