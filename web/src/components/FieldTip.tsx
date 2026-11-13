import { useEffect, useState } from 'react'

// A field's help: an ⓘ beside its label, not inside it (inside, its text became part of the
// field's name). It is a button so keyboard and touch can open it (CSS shows the text on hover
// and focus, and keeps it while the pointer is on the text); the field points at the same text
// with aria-describedby={id}. Escape puts it away without moving the pointer or focus (WCAG
// 1.4.13), until either leaves and comes back.
export default function FieldTip({ id, about, text }: { id: string; about: string; text: string }) {
  const [hovered, setHovered] = useState(false)
  const [focused, setFocused] = useState(false)
  const [dismissed, setDismissed] = useState(false)
  const shown = (hovered || focused) && !dismissed

  useEffect(() => {
    if (!shown) return
    // In the capture phase, and stopped there: Escape closes the tip alone, never the dialog
    // or the list it sits in, as an open Select's does.
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.stopPropagation()
      setDismissed(true)
    }
    document.addEventListener('keydown', onKey, true)
    return () => document.removeEventListener('keydown', onKey, true)
  }, [shown])

  return (
    <span
      className={dismissed ? 'tip-wrap dismissed' : 'tip-wrap'}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => {
        setHovered(false)
        if (!focused) setDismissed(false)
      }}
    >
      <button
        type="button"
        className="tip"
        aria-label={`About ${about}`}
        aria-describedby={id}
        onFocus={() => setFocused(true)}
        onBlur={() => {
          setFocused(false)
          setDismissed(false)
        }}
      >
        {/* An SVG, not the ⓘ character: no UI font carries that glyph, so the OS drew it. */}
        <svg viewBox="0 0 16 16" aria-hidden="true">
          <circle cx="8" cy="8" r="6.25" />
          <path d="M8 7.25v3.5M8 5.25v.01" />
        </svg>
      </button>
      <span role="tooltip" id={id} className="tip-text">
        {text}
      </span>
    </span>
  )
}
