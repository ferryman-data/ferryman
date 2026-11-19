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
