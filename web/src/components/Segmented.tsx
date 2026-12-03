import { useThumbSlide } from '../lib/useThumbSlide'

// Two or three short choices, one chosen, as a segmented control (the Harbor board's): radios
// underneath, so arrow keys move the choice and a screen reader hears a radio group. Inside a
// fieldset the legend names it; on its own, pass ariaLabel. A longer list stays a row of radios.
// The chosen segment is marked by one thumb that slides to it (lib/useThumbSlide).
// The most choices a segmented control takes; a longer list is a row of radios.
export const SEGMENTED_MAX = 3

export default function Segmented({
  name,
  value,
  options,
  onChange,
  ariaLabel,
}: {
  name: string
  value: string
  options: { value: string; label: string }[]
  onChange: (value: string) => void
  ariaLabel?: string
}) {
  const box = useThumbSlide<HTMLDivElement>(value)
  return (
    <div ref={box} className="segmented" role={ariaLabel ? 'radiogroup' : undefined} aria-label={ariaLabel}>
      <span className="seg-thumb" hidden />
      {options.map((o) => (
        <label key={o.value} className={o.value === value ? 'seg-option on' : 'seg-option'}>
          <input
            type="radio"
            name={name}
            value={o.value}
            checked={o.value === value}
            onChange={() => onChange(o.value)}
          />
          {o.label}
        </label>
      ))}
    </div>
  )
}
