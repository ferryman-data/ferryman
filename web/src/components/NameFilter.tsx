// A list's filter by name: a visible word like the other filters, and an accessible name that
// contains it and says what it filters.
export default function NameFilter({
  word = 'Name',
  ariaLabel,
  value,
  onChange,
}: {
  word?: string
  ariaLabel: string
  value: string
  onChange: (value: string) => void
}) {
  return (
    <label className="pager-filter">
      <span>{word}</span>
      <input
        type="search"
        className="name-filter"
        aria-label={ariaLabel}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
    </label>
  )
}
