import { useState } from 'react'
import { SearchIcon } from './ActionIcons'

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
  // What is typed, until `value` catches up with it: a filter held in the address comes back a
  // render later, and an input given its old value meanwhile puts the caret at the end. `sent` is
  // what `value` may still pass through on the way; anything else is a change made elsewhere
  // (Clear filters, Back), which wins.
  const [typing, setTyping] = useState<{ text: string; sent: string[] } | null>(null)
  const [seen, setSeen] = useState(value)
  if (value !== seen) {
    setSeen(value)
    if (typing && (value === typing.text || !typing.sent.includes(value))) setTyping(null)
  }
  const type = (text: string) => {
    setTyping({ text, sent: [...(typing?.sent ?? []), text] })
    onChange(text)
  }
  return (
    <label className="pager-filter">
      <span>{word}</span>
      <span className="search-box">
        <SearchIcon />
        <input
          type="search"
          className="name-filter"
          aria-label={ariaLabel}
          value={typing?.text ?? value}
          onChange={(e) => type(e.target.value)}
        />
      </span>
    </label>
  )
}
