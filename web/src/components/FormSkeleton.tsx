// An edit page's form before what it edits has answered, in the form's own card: its classes, so
// the card has its loaded width and layout (the connection and credential forms' columns, the role
// form's two fields over its permission groups), a label and a field's height for each field,
// and its actions. Bars only, as every skeleton: the words are for assistive tech.
export default function FormSkeleton({
  className,
  fields,
  fieldsClass,
  groups = 0,
  label,
}: {
  // The loaded form's own classes (`card form form-page`, `card form roles-editor` …).
  className: string
  fields: number
  // A wrapper the loaded form lays its fields out in (the role form's `role-fields`).
  fieldsClass?: string
  // Boxes the loaded form groups its choices in (the role form's permission groups).
  groups?: number
  label: string
}) {
  const bars = (n: number) => Array.from({ length: n }, (_, i) => i)
  const fieldBars = bars(fields).map((i) => (
    <div key={i} className="field">
      <span className="sk-line">
        <span className="skeleton sk-word" />
      </span>
      <span className="skeleton sk-input" />
    </div>
  ))
  return (
    <div className={className}>
      <span className="visually-hidden">{label}</span>
      {fieldsClass ? <div className={fieldsClass}>{fieldBars}</div> : fieldBars}
      {groups > 0 && (
        <div className="perm-groups">
          {bars(groups).map((g) => (
            <div key={g} className="sk-group">
              <span className="sk-line">
                <span className="skeleton sk-word" />
              </span>
              {bars(3).map((i) => (
                <span key={i} className="sk-line">
                  <span className="skeleton sk-check" />
                </span>
              ))}
            </div>
          ))}
        </div>
      )}
      <div className="actions">
        <span className="skeleton sk-action" />
      </div>
    </div>
  )
}

// The connector picker before the catalog has answered: its two steps, each a legend's bar over
// the option cards it will offer, which stand on the page as the loaded ones do. A card is the
// option card itself, holding bars for its title and, for a role, its line.
export function PickerSkeleton({ label }: { label: string }) {
  const bars = (n: number) => Array.from({ length: n }, (_, i) => i)
  return (
    <div className="form picker-page">
      <span className="visually-hidden">{label}</span>
      {[3, 6].map((cards, step) => (
        <div key={step} className="picker-step">
          <div className="sk-line sk-legend-line">
            <span className="skeleton sk-word" />
          </div>
          <div className="choice-grid">
            {bars(cards).map((i) => (
              <div key={i} className="option-card sk-option">
                <span>
                  <span className="sk-line">
                    <span className="skeleton sk-word" />
                  </span>
                  {step === 0 && (
                    <span className="sk-line">
                      <span className="skeleton sk-legend" />
                    </span>
                  )}
                </span>
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  )
}
