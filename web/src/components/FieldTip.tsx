// A field's help: an ⓘ beside its label, not inside it (inside, its text became part of the
// field's name). It is a button so keyboard and touch can open it (CSS shows the text on hover
// and focus); the field points at the same text with aria-describedby={id}.
export default function FieldTip({ id, about, text }: { id: string; about: string; text: string }) {
  return (
    <span className="tip-wrap">
      <button type="button" className="tip" aria-label={`About ${about}`} aria-describedby={id}>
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
