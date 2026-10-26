import Tooltip from './Tooltip'

interface Props {
  // The accessible name carries the row ("Delete orders"); title is the short tooltip, shown on
  // hover and keyboard focus (Tooltip), not a `title` attribute.
  label: string
  title: string
  disabled?: boolean
  onClick: () => void
}

// Every row delete is this button (it was a red text link on Users and an icon elsewhere).
export default function DeleteButton({ label, title, disabled, onClick }: Props) {
  return (
    <Tooltip text={title}>
      <button
        type="button"
        className="btn-icon danger"
        disabled={disabled}
        aria-label={label}
        onClick={onClick}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M4 7h16M10 7V4.5h4V7M6.5 7l1 12.5h9L17.5 7" />
        </svg>
      </button>
    </Tooltip>
  )
}
