// A field's help: one line or two under its control, always shown, and the control points at it
// with aria-describedby={id}. Never inside the label, whose text is the field's name. (It was an
// ⓘ tip beside the label until the Harbor board put help under the field.)
export default function FieldHelp({ id, text }: { id: string; text: string }) {
  return (
    <p id={id} className="field-help">
      {text}
    </p>
  )
}
