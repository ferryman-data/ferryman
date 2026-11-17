// A list's filter by name: a visible word like the other filters, a search glass inside the box,
// and an accessible name that contains the word and says what it filters.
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
      <span className="search-box">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M4 11a7 7 0 1 0 14 0 7 7 0 1 0-14 0M20 20l-3.5-3.5" />
        </svg>
        <input
          type="search"
          className="name-filter"
          aria-label={ariaLabel}
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
      </span>
    </label>
  )
}
